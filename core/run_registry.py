"""Реестр живых запусков: журнал эфира, подписка с курсором, владение задачей.

Запуск принадлежит ядру: он живёт, пока живо приложение, независимо от того,
смотрит ли на него окно. Окно — подписчик с отметкой, до которой досмотрело.
"""
from __future__ import annotations

import asyncio
import copy
import time
import uuid
from collections import deque
from typing import Any, Dict, List, Optional, Tuple

ACTIVE_STATUSES = {'running', 'awaiting'}
BUFFER_EVENTS = 2000            # сколько событий держим для догоняющей подписки
KEEP_FINISHED_SECONDS = 60.0    # сколько финальное состояние живёт в памяти


class RunRecord:
    def __init__(self, body: Dict[str, Any]):
        self.run_id = str(body.get('run_id') or '').strip() or uuid.uuid4().hex
        self.session_id = body.get('session_id') or None
        self.branch = body.get('branch') or 'main'
        self.body = dict(body)
        self.epoch = uuid.uuid4().hex
        self.seq = 0
        self.status = 'running'
        self.error = ''
        self.events: deque = deque(maxlen=BUFFER_EVENTS)
        self.task: Optional[asyncio.Task] = None
        self.journal = None            # core.chat_runs.ChatRunJournal
        self.collector = None          # app._RunSegmentCollector
        self.pending_request = None    # пауза пайплайна: payload события pipeline_pause
        self.final_state: Dict[str, Any] = {}
        self.final_parts: List[str] = []
        self.created_at = time.time()
        self.updated_at = self.created_at
        self.finished_at: Optional[float] = None
        self.version = 0
        self._changed = asyncio.Event()

    # --- проекция -----------------------------------------------------
    def projection(self) -> List[Dict[str, Any]]:
        if self.journal is not None:
            try:
                message = self.journal.visible_message()
                return list(message.additional_kwargs.get('run_segments') or [])
            except Exception:
                pass
        if self.collector is not None:
            try:
                return [dict(segment) for segment in self.collector.segments]
            except Exception:
                pass
        return []

    def brief(self) -> Dict[str, Any]:
        return {'run_id': self.run_id, 'epoch': self.epoch, 'seq': self.seq,
                'session_id': self.session_id, 'branch': self.branch,
                'status': self.status, 'error': self.error,
                'created_at': self.created_at, 'updated_at': self.updated_at,
                'pending_request': copy.deepcopy(self.pending_request)}

    def state(self) -> Dict[str, Any]:
        result = self.brief()
        result['segments'] = self.projection()
        return result

    # --- эфир ---------------------------------------------------------
    def publish(self, event: Dict[str, Any]) -> None:
        event = dict(event or {})
        event.pop('seq', None)
        event.pop('epoch', None)
        self.seq += 1
        event['seq'] = self.seq
        event['epoch'] = self.epoch
        self.events.append(event)
        if event.get('type') == 'content':
            self.final_parts.append(str(event.get('delta') or ''))
        elif event.get('type') in {'content_interim', 'content_reset'}:
            self.final_parts.clear()
        elif event.get('type') == 'done':
            self.final_state = event.get('state') or {}
        self.updated_at = time.time()
        self.version += 1
        previous, self._changed = self._changed, asyncio.Event()
        previous.set()

    def replay(self, cursor: int) -> Tuple[List[Dict[str, Any]], int]:
        """События после курсора. Курсор старше буфера — снимок вместо дыр."""
        if self.events:
            first = self.events[0]['seq']
            if cursor + 1 < first:
                snapshot = {'type': 'run_snapshot', 'gap': True, 'seq': self.seq,
                            'epoch': self.epoch, 'status': self.status,
                            'segments': self.projection(),
                            'pending_request': copy.deepcopy(self.pending_request)}
                return [snapshot], self.seq
            return [dict(event) for event in self.events if event['seq'] > cursor], self.seq
        return [], self.seq

    async def _wait_change(self, version: int) -> None:
        if self.version != version:
            return
        await self._changed.wait()

    async def stream(self, after: int = 0):
        """Асинхронный генератор событий для одной подписки."""
        cursor = max(0, int(after or 0))
        while True:
            batch, cursor = self.replay(cursor)
            for event in batch:
                yield event
            if self.status not in ACTIVE_STATUSES:
                tail, cursor = self.replay(cursor)
                if not tail:
                    return
                continue
            version = self.version
            batch, cursor = self.replay(cursor)
            if batch:
                continue
            await self._wait_change(version)

    # --- пауза --------------------------------------------------------
    def set_pause(self, payload: Dict[str, Any]) -> None:
        self.pending_request = copy.deepcopy(payload)
        self.status = 'awaiting'
        self.updated_at = time.time()

    def clear_pause(self) -> None:
        if self.pending_request is not None:
            self.pending_request = None
            if self.status == 'awaiting':
                self.status = 'running'
        self.updated_at = time.time()


class RunRegistry:
    def __init__(self):
        self._runs: Dict[str, RunRecord] = {}
        self._run_locks: Dict[Tuple[str, str], asyncio.Lock] = {}
        self._lock = asyncio.Lock()

    def run_lock(self, session_id, branch) -> asyncio.Lock:
        key = (str(session_id or ''), str(branch or 'main'))
        return self._run_locks.setdefault(key, asyncio.Lock())

    def get(self, run_id: str) -> Optional[RunRecord]:
        return self._runs.get(str(run_id or ''))

    def _prune(self) -> None:
        now = time.time()
        for run_id, record in list(self._runs.items()):
            if record.finished_at and now - record.finished_at > KEEP_FINISHED_SECONDS:
                if record.task is None or record.task.done():
                    self._runs.pop(run_id, None)

    def active(self, session_id=None, branch=None, include_finished=False) -> List[RunRecord]:
        self._prune()
        result = []
        for record in self._runs.values():
            if not include_finished and record.status not in ACTIVE_STATUSES:
                continue
            if session_id is not None and record.session_id != session_id:
                continue
            if branch is not None and record.branch != branch:
                continue
            result.append(record)
        result.sort(key=lambda item: item.created_at)
        return result

    def has_active(self, session_id, branch=None) -> bool:
        return bool(self.active(session_id, branch))

    def active_session_ids(self) -> set:
        return {record.session_id for record in self.active() if record.session_id}

    async def begin(self, body, runner):
        """Зарегистрировать запуск и стартовать задачу ядра.

        Возвращает (record, started). started=False — такой запуск уже идёт,
        вызывающий должен подписаться на существующий.
        """
        async with self._lock:
            self._prune()
            run_id = str((body or {}).get('run_id') or '').strip()
            existing = self._runs.get(run_id) if run_id else None
            if existing is not None and existing.status in ACTIVE_STATUSES:
                return existing, False
            record = RunRecord(body or {})
            self._runs[record.run_id] = record
        record.task = asyncio.create_task(runner(record))
        record.task.add_done_callback(lambda task, rid=record.run_id: self._task_done(rid, task))
        return record, True

    def _task_done(self, run_id: str, task: asyncio.Task) -> None:
        record = self._runs.get(run_id)
        if record is None:
            return
        if record.status in ACTIVE_STATUSES:
            record.status = 'stopped' if task.cancelled() else 'interrupted'
            if not task.cancelled() and task.exception() is not None:
                record.error = str(task.exception())
            record.finished_at = time.time()
        elif not task.cancelled() and task.exception() is not None:
            record.error = record.error or str(task.exception())
        # Разбудить подписчиков: конец задачи не всегда сопровождается публикацией.
        record.version += 1
        previous, record._changed = record._changed, asyncio.Event()
        previous.set()

    def cancel(self, run_id: str) -> bool:
        record = self.get(run_id)
        if record is None or record.task is None or record.task.done():
            return False
        record.task.cancel()
        return True


run_registry = RunRegistry()
