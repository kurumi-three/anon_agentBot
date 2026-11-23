"""Synchronous facade over cancellable async HTTP requests.

Only the request owned by this invocation is cancelled. The streaming queue is
bounded, and leaving the context closes the socket and joins its producer.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import queue
import threading
import time

import httpx


class RequestCancelled(RuntimeError):
    pass


class RequestDeadlineExceeded(httpx.TimeoutException):
    pass


def _timeout(value):
    return httpx.Timeout(value, connect=min(value, 10), write=min(value, 10), pool=min(value, 5))


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "0.0.0.0"})


def _is_loopback(url: str) -> bool:
    try:
        return (httpx.URL(url).host or "").lower() in _LOOPBACK_HOSTS
    except Exception:  # noqa: BLE001
        return False


def _client(timeout, url: str) -> "httpx.AsyncClient":
    """Build a client that never routes loopback traffic through a proxy.

    httpx defaults to ``trust_env=True``, which on Windows reads the proxy from
    the registry. With a system proxy configured (common in mainland networks)
    that sends ``http://127.0.0.1:11434`` to the proxy as well, so a local model
    server answers 502 for a request that never left the machine. Corporate
    proxies stay enabled for every non-loopback host.
    """
    from personai.common.http_tls import verified_ssl_context

    trust_env = not _is_loopback(url)
    return httpx.AsyncClient(timeout=_timeout(timeout), trust_env=trust_env,
                             verify=verified_ssl_context(trust_env=trust_env))


async def _controlled(operation, should_stop, deadline):
    async def watch():
        while not should_stop():
            await asyncio.sleep(.05)
    if should_stop():
        operation.close()
        raise RequestCancelled('模型请求已取消')
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        operation.close()
        raise RequestDeadlineExceeded('模型请求超过总等待时限')
    task = asyncio.create_task(operation)
    monitor = asyncio.create_task(watch())
    try:
        done, _ = await asyncio.wait((task, monitor), timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
        if monitor in done or should_stop():
            raise RequestCancelled('模型请求已取消')
        if task in done:
            return await task
        raise RequestDeadlineExceeded('模型请求超过总等待时限')
    finally:
        task.cancel()
        monitor.cancel()
        await asyncio.gather(task, monitor, return_exceptions=True)


def post(url, *, headers, json, timeout, should_stop=None, deadline=None):
    stop = should_stop or (lambda: False)
    deadline = deadline if deadline is not None else time.monotonic() + timeout
    async def request():
        async with _client(timeout, url) as client:
            return await client.post(url, headers=headers, json=json)
    return asyncio.run(_controlled(request(), stop, deadline))


class _Response:
    def __init__(self, status_code, content, receive, *, headers=None):
        self.status_code = status_code
        self.headers = httpx.Headers(headers)
        self._content = content
        self._receive = receive

    def read(self):
        return self._content

    def iter_text(self):
        while True:
            kind, value = self._receive()
            if kind == 'end':
                return
            if kind != 'data':
                raise RuntimeError('无效的流式响应顺序')
            yield value


@contextmanager
def stream(method, url, *, headers, json, timeout, should_stop=None, deadline=None):
    abort = threading.Event()
    external_stop = should_stop or (lambda: False)
    stop = lambda: abort.is_set() or external_stop()
    deadline = deadline if deadline is not None else time.monotonic() + timeout
    output = queue.Queue(maxsize=8)

    async def emit(kind, value):
        while not stop():
            try:
                output.put_nowait((kind, value))
                return
            except queue.Full:
                await asyncio.sleep(.01)
        raise RequestCancelled('模型请求已取消')

    async def request():
        async with _client(timeout, url) as client:
            async with client.stream(method, url, headers=headers, json=json) as response:
                content = await response.aread() if response.status_code >= 400 else b''
                await emit('response', (response.status_code, content, response.headers))
                if response.status_code < 400:
                    async for chunk in response.aiter_text():
                        await emit('data', chunk)
                await emit('end', None)

    def produce():
        try:
            asyncio.run(_controlled(request(), stop, deadline))
        except BaseException as exc:
            while not abort.is_set():
                try:
                    output.put(('error', exc), timeout=.05)
                    return
                except queue.Full:
                    continue

    def receive():
        while True:
            if external_stop():
                raise RequestCancelled('模型请求已取消')
            if time.monotonic() >= deadline:
                raise RequestDeadlineExceeded('模型请求超过总等待时限')
            try:
                kind, value = output.get(timeout=.05)
            except queue.Empty:
                if not worker.is_alive():
                    raise RuntimeError('流式连接已关闭')
                continue
            if kind == 'error':
                raise value
            return kind, value

    worker = threading.Thread(target=produce, name='provider-http-stream', daemon=True)
    worker.start()
    try:
        kind, value = receive()
        if kind != 'response':
            raise RuntimeError('模型服务未返回响应头')
        yield _Response(value[0], value[1], receive, headers=value[2])
    finally:
        abort.set()
        worker.join(timeout=2)


def get_bytes(url, *, headers, timeout, max_bytes, should_stop=None):
    """Bounded, cancelable metadata read; credentials are never redirected."""
    stop = should_stop or (lambda: False)
    deadline = time.monotonic() + timeout
    async def request():
        async with _client(timeout, url) as client:
            async with client.stream('GET', url, headers=headers, follow_redirects=False) as response:
                response.raise_for_status()
                payload = bytearray()
                async for chunk in response.aiter_bytes():
                    payload.extend(chunk)
                    if len(payload) > max_bytes:
                        raise ValueError('模型列表过大，请手动填写模型名。')
                return bytes(payload)
    return asyncio.run(_controlled(request(), stop, deadline))
