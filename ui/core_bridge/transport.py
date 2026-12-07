"""Запросы GUI к ядру с отменой при выходе и без прокси для loopback.

Обмен с ядром идёт через один постоянный цикл событий в отдельном потоке.
Раньше на каждый запрос вызывался asyncio.run(): создавался и полностью
демонтировался цикл, httpx.AsyncClient, пул соединений и пул потоков для
резолва имён. За долгую генерацию это тысячи циклов создания/уничтожения и
столько же циклического мусора, который затем обходил сборщик мусора в
потоках пула Qt. Трассы падений указывали ровно туда:
gc_collect_main -> gen_traverse -> _PyFrame_Traverse -> visit_decref.
"""
import asyncio
import concurrent.futures
import socket
import threading
import weakref
from contextlib import contextmanager
from ipaddress import ip_address
from urllib.parse import urlparse
import httpx

from ui.core_bridge.errors import CoreUnavailable

_clients = weakref.WeakSet()
_lock = threading.RLock()
_closing = False

MAX_CONCURRENT_REQUESTS = 8
# Слот ждём недолго: длинный запрос (MCP, импорт изображений) не должен
# задерживать короткий опрос ядра. Не дождались — выполняем без слота.
_SLOT_WAIT_SECONDS = 5.0
_UNSET = object()
_CANCELLED_MESSAGE = 'Запрос отменён при завершении интерфейса.'
_CLOSED_MESSAGE = 'Интерфейс завершает работу.'
# Потеря соединения: ядро перезапустилось или соединение оборвалось.
_CONNECTION_ERRORS = (httpx.ConnectError, httpx.RemoteProtocolError,
                      httpx.ReadError, httpx.WriteError, httpx.CloseError)


def _guard_seconds(timeout):
    """Сколько ждать мост, если цикл событий перестал отвечать."""
    if timeout is _UNSET or timeout is None:
        return None
    if isinstance(timeout, (int, float)):
        return max(30.0, float(timeout) * 2 + 15.0)
    values = []
    for name in ('connect', 'read', 'write', 'pool'):
        value = getattr(timeout, name, None)
        if isinstance(value, (int, float)):
            values.append(float(value))
    if not values:
        return None
    return max(30.0, max(values) * 2 + 15.0)


class _Bridge:
    """Один постоянный цикл событий на весь интерфейс."""

    def __init__(self):
        self._guard = threading.RLock()
        self._loop = None
        self._thread = None
        self._clients = {}
        self._tasks = set()
        self._semaphore = None
        self._stopping = False
        self._finished = threading.Event()

    # --- жизненный цикл -------------------------------------------------
    def loop(self):
        with self._guard:
            if self._stopping:
                raise RuntimeError(_CLOSED_MESSAGE)
            loop, thread = self._loop, self._thread
            if loop is not None and thread is not None:
                if thread.is_alive() and loop.is_running():
                    return loop
            return self._start()

    def loop_if_running(self):
        with self._guard:
            loop, thread = self._loop, self._thread
        if loop is None or thread is None:
            return None
        if not thread.is_alive() or not loop.is_running():
            return None
        return loop

    def _start(self):
        loop = asyncio.new_event_loop()
        ready = threading.Event()
        self._finished.clear()
        thread = threading.Thread(target=self._run, name='toshy-core-bridge',
                                  args=(loop, ready), daemon=True)
        self._loop, self._thread = loop, thread
        thread.start()
        if not ready.wait(10.0):
            raise RuntimeError('Не удалось запустить обмен с ядром.')
        return loop

    def _run(self, loop, ready):
        asyncio.set_event_loop(loop)
        self._semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
        loop.call_soon(ready.set)
        try:
            loop.run_forever()
        finally:
            self._dispose(loop)
            with self._guard:
                self._loop = None
                self._thread = None
            self._finished.set()

    def _dispose(self, loop):
        try:
            loop.run_until_complete(self._cancel_pending())
        except Exception:
            pass
        clients = list(self._clients.values())
        self._clients.clear()
        for client in clients:
            try:
                loop.run_until_complete(client.aclose())
            except Exception:
                pass
        try:
            loop.run_until_complete(loop.shutdown_asyncgens())
        except Exception:
            pass
        try:
            loop.run_until_complete(loop.shutdown_default_executor())
        except Exception:
            pass
        try:
            loop.close()
        except Exception:
            pass

    async def _cancel_pending(self):
        pending = [task for task in list(self._tasks) if not task.done()]
        for task in pending:
            task.cancel()
        if not pending:
            return
        try:
            await asyncio.wait(pending, timeout=3.0)
        except Exception:
            pass

    def stop(self):
        with self._guard:
            self._stopping = True
            loop, thread = self._loop, self._thread
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(loop.stop)
        except RuntimeError:
            pass
        if thread is not None and thread is not threading.current_thread():
            thread.join(5.0)

    def wait_stopped(self, milliseconds=5000):
        thread = self._thread
        if thread is None or thread is threading.current_thread():
            return True
        thread.join(max(0.0, milliseconds / 1000.0))
        return not thread.is_alive()

    # --- работа ---------------------------------------------------------
    async def client_for(self, key, options):
        client = self._clients.get(key)
        if client is None or client.is_closed:
            client = httpx.AsyncClient(**options)
            self._clients[key] = client
        return client

    async def drop_client(self, key):
        """Ядро перезапустилось — выкидываем клиента вместе с мёртвыми соединениями."""
        client = self._clients.pop(key, None)
        if client is not None:
            try:
                await client.aclose()
            except Exception:
                pass

    async def _run_job(self, build):
        task = asyncio.current_task()
        self._tasks.add(task)
        semaphore, held = self._semaphore, False
        try:
            if semaphore is not None:
                try:
                    await asyncio.wait_for(semaphore.acquire(), _SLOT_WAIT_SECONDS)
                    held = True
                except (asyncio.TimeoutError, TimeoutError):
                    held = False
            return await build()
        finally:
            if held:
                semaphore.release()
            self._tasks.discard(task)

    def submit(self, build, guard_seconds=None):
        """Выполнить корутину в постоянном цикле и дождаться результата."""
        loop = self.loop()
        if threading.current_thread() is self._thread:
            raise RuntimeError('Запрос к ядру нельзя выполнять из потока обмена.')
        wrapper = self._run_job(build)
        try:
            future = asyncio.run_coroutine_threadsafe(wrapper, loop)
        except RuntimeError as error:
            wrapper.close()
            raise RuntimeError(_CLOSED_MESSAGE) from error
        try:
            if guard_seconds is None:
                return future.result()
            return future.result(guard_seconds)
        except concurrent.futures.TimeoutError as error:
            future.cancel()
            raise RuntimeError('Ядро не отвечает: запрос не завершился за отведённое время.') from error
        except concurrent.futures.CancelledError as error:
            raise RuntimeError(_CANCELLED_MESSAGE) from error


_bridge = _Bridge()


class CoreHttpClient:
    def __init__(self, base_url=None, **options):
        self.base_url = base_url
        self.options = options
        self._timeout = options.get('timeout', _UNSET)
        self._client_options = {name: value for name, value in options.items() if name != 'timeout'}
        self._key = (base_url, tuple(sorted((name, repr(value))
                                            for name, value in self._client_options.items())))
        self._closed = False
        self._jobs = set()
        self._stream_client = None
        self._stream_thread = None
        self._stream_socket = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    async def _perform(self, method, url, kwargs, timeout):
        client = await _bridge.client_for(self._key, self._client_options)
        if timeout is _UNSET:
            return await client.request(method, url, **kwargs)
        return await client.request(method, url, timeout=timeout, **kwargs)

    def _send(self, method, url, kwargs, timeout):
        async def send():
            if self._closed:
                raise RuntimeError(_CANCELLED_MESSAGE)
            task = asyncio.current_task()
            with _lock:
                if self._closed:
                    raise RuntimeError(_CANCELLED_MESSAGE)
                self._jobs.add(task)
            try:
                try:
                    return await self._perform(method, url, kwargs, timeout)
                except _CONNECTION_ERRORS:
                    # Ядро перезапустилось: общие keep-alive соединения мертвы.
                    # Клиент выбрасываем, безопасные запросы повторяем один раз.
                    await _bridge.drop_client(self._key)
                    if method in ('GET', 'HEAD'):
                        try:
                            return await self._perform(method, url, kwargs, timeout)
                        except _CONNECTION_ERRORS as error:
                            raise CoreUnavailable(error)
                    raise CoreUnavailable()
            finally:
                with _lock:
                    self._jobs.discard(task)
        return send

    def request(self, method, url, **kwargs):
        if self._closed:
            raise RuntimeError(_CANCELLED_MESSAGE)
        timeout = kwargs.pop('timeout', self._timeout)
        return _bridge.submit(self._send(method, url, kwargs, timeout),
                              _guard_seconds(timeout))

    def get(self, url, **kwargs):
        return self.request('GET', url, **kwargs)

    def post(self, url, **kwargs):
        return self.request('POST', url, **kwargs)

    def put(self, url, **kwargs):
        return self.request('PUT', url, **kwargs)

    def patch(self, url, **kwargs):
        return self.request('PATCH', url, **kwargs)

    def delete(self, url, **kwargs):
        return self.request('DELETE', url, **kwargs)

    def head(self, url, **kwargs):
        return self.request('HEAD', url, **kwargs)

    @contextmanager
    def stream(self, method, url, **kwargs):
        # Поток ChatStreamWorker сохраняет свой протокол остановки генерации.
        with _lock:
            if self._closed:
                raise RuntimeError(_CLOSED_MESSAGE)
            if self._stream_client is None:
                self._stream_client = httpx.Client(**self.options)
            self._stream_thread = threading.get_ident()
            client = self._stream_client
        try:
            with client.stream(method, url, **kwargs) as response:
                stream = response.extensions.get('network_stream')
                with _lock:
                    self._stream_socket = stream.get_extra_info('socket') if stream else None
                    closed = self._closed
                if closed:
                    self.interrupt_stream()
                    raise RuntimeError(_CLOSED_MESSAGE)
                yield response
        except (httpx.ConnectError, httpx.ConnectTimeout) as error:
            raise CoreUnavailable(error)
        finally:
            with _lock:self._stream_socket = None
            client.close()

    def interrupt_stream(self):
        with _lock:connection = self._stream_socket
        if connection is not None:
            try:connection.shutdown(socket.SHUT_RDWR)
            except OSError:pass

    def close(self):
        with _lock:
            self._closed = True
            jobs = [task for task in self._jobs if not task.done()]
            self._jobs.clear()
            stream = self._stream_client
        if jobs:
            loop = _bridge.loop_if_running()
            if loop is not None:
                for task in jobs:
                    try:
                        loop.call_soon_threadsafe(task.cancel)
                    except RuntimeError:
                        break
        if stream is not None:
            if self._stream_thread == threading.get_ident():stream.close()
            else:self.interrupt_stream()


def close_core_clients():
    global _closing
    with _lock:
        _closing = True
        clients = list(_clients)
    for client in clients:
        client.close()
    _bridge.stop()


from ui.shutdown import on_shutdown
on_shutdown(close_core_clients, wait=_bridge.wait_stopped)


def core_http_client(base_url, **kwargs):
    host = urlparse(base_url).hostname or ''
    try:
        local = ip_address(host).is_loopback
    except ValueError:
        local = host.casefold() == 'localhost'
    with _lock:
        if _closing:
            raise RuntimeError(_CLOSED_MESSAGE)
        client = CoreHttpClient(base_url, trust_env=not local, **kwargs)
        _clients.add(client)
        return client
