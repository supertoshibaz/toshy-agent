"""Слоты запросов к локальному серверу модели.

По умолчанию два слота на адрес модели. Число слотов
задаётся в config.yaml верхним ключом model_parallel_requests (1..16).
Раньше единица была жёстко зашита, поэтому второй чат ждал первый, даже
если сервер модели готов принять несколько запросов.
"""
import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from weakref import WeakKeyDictionary

_loops = WeakKeyDictionary()
_held = ContextVar('local_model_slots', default=frozenset())
DEFAULT_SLOTS = 2   # два чата могут генерировать одновременно
MAX_SLOTS = 16
_default_slots = DEFAULT_SLOTS


def set_default_slots(value) -> None:
    """Вызывается при старте ядра из конфигурации."""
    global _default_slots
    try:
        count = int(value)
    except (TypeError, ValueError):
        count = DEFAULT_SLOTS
    _default_slots = max(1, min(MAX_SLOTS, count))


def default_slots() -> int:
    return _default_slots


def _connection_slots(connection) -> int:
    options = getattr(connection, 'options', None)
    if isinstance(options, dict):
        value = options.get('parallel_requests')
        if value is not None:
            try:
                return max(1, min(MAX_SLOTS, int(value)))
            except (TypeError, ValueError):
                pass
    return _default_slots


class _Gate:
    def __init__(self, limit: int):
        self.condition = asyncio.Condition()
        self.limit = limit
        self.in_flight = 0
        self.waiting_users = 0

    def _free(self) -> bool:
        return self.in_flight < self.limit

    async def acquire(self, auxiliary: bool) -> None:
        async with self.condition:
            if not auxiliary:
                self.waiting_users += 1
            try:
                await self.condition.wait_for(
                    lambda: self._free() and (not auxiliary or not self.waiting_users))
                self.in_flight += 1
            finally:
                if not auxiliary:
                    self.waiting_users -= 1
                self.condition.notify_all()

    async def release(self) -> None:
        async with self.condition:
            self.in_flight = max(0, self.in_flight - 1)
            self.condition.notify_all()


@asynccontextmanager
async def model_slot(connection, *, auxiliary=False):
    if connection.mode != 'local':
        yield
        return
    key = connection.base_url.rstrip('/').removesuffix('/v1')
    if key in _held.get():
        yield
        return
    limit = _connection_slots(connection)
    gates = _loops.setdefault(asyncio.get_running_loop(), {})
    gate = gates.get(key)
    if gate is None or gate.limit != limit:
        gate = gates[key] = _Gate(limit)
    await gate.acquire(auxiliary)
    token = _held.set(_held.get() | {key})
    try:
        yield
    finally:
        _held.reset(token)
        await gate.release()
