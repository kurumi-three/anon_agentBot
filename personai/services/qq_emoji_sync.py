"""Explicit import of favorites from the authenticated robot account."""
from __future__ import annotations

import asyncio
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import contextmanager
import threading
import time
from urllib.parse import urljoin, urlsplit, urlunsplit

from personai.channels import qq_emoji
from personai.channels.qq_channel import load_qq_settings
from personai.config import get_personai_dir

_lock = threading.RLock()
_sources: dict[tuple[str, str], 'FavoriteEmojiSource'] = {}
MAX_SYNC_SECONDS = 120
MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024


def _key(bot_id: str) -> tuple[str, str]:
    return str(get_personai_dir().resolve()), bot_id


def current_source() -> FavoriteEmojiSource:
    settings = load_qq_settings(with_token=False)
    with _lock:
        source = _sources.get(_key(settings.bot_id))
    if not settings.enabled or source is None or not source.available():
        raise ValueError('请先启用 QQ 渠道并连接机器人账号，再同步收藏表情。')
    return source


@contextmanager
def bind_favorites(source: FavoriteEmojiSource):
    key = _key(source.bot_id)
    with _lock:
        _sources[key] = source
    try:
        yield source
    finally:
        with _lock:
            if _sources.get(key) is source:
                _sources.pop(key)
        source.close()


class FavoriteEmojiSource:
    def __init__(self, channel, settings, loop):
        self.bot_id, self.url = settings.bot_id, settings.url
        self._channel, self._loop = channel, loop
        self._closed = threading.Event()
        self._tasks: set[asyncio.Task] = set()
        self.gate = threading.Lock()

    def close(self) -> None:
        self._closed.set()
        for task in tuple(self._tasks):
            task.cancel()

    def available(self) -> bool:
        settings = load_qq_settings(with_token=False)
        with _lock:
            bound = _sources.get(_key(self.bot_id)) is self
        return (bound and not self._closed.is_set() and self._loop.is_running()
                and settings.enabled and settings.bot_id == self.bot_id and settings.url == self.url)

    async def _fetch(self) -> list:
        task = asyncio.current_task()
        self._tasks.add(task)
        try:
            if self._closed.is_set():
                raise ValueError('QQ 连接已断开，请重新连接后同步。')
            return await self._channel.call_list('fetch_custom_face', {'count': qq_emoji.MAX_ITEMS}, timeout=8)
        finally:
            self._tasks.discard(task)

    def fetch(self, should_stop) -> list[str]:
        # Called by an admin worker, never by the socket event loop.
        if not self.available():
            raise ValueError('QQ 连接或账号已变化，请重新连接后同步。')
        try:
            if asyncio.get_running_loop() is self._loop:
                raise ValueError('收藏同步需要在后台工作线程中执行。')
        except RuntimeError:
            pass
        work = self._fetch()
        try:
            future = asyncio.run_coroutine_threadsafe(work, self._loop)
        except RuntimeError:
            work.close()
            raise ValueError('QQ 连接已关闭。') from None
        try:
            deadline = time.monotonic() + 9
            while time.monotonic() < deadline:
                if should_stop():
                    return []
                if not self.available():
                    raise ValueError('QQ 连接或账号已变化，请重新连接后同步。')
                try:
                    rows = future.result(timeout=.1)
                    break
                except FutureTimeout:
                    continue
                except Exception:
                    raise ValueError('读取 QQ 收藏失败；请确认 NapCat 支持 fetch_custom_face，并在 QQ 中打开收藏表情后重试。') from None
            else:
                raise ValueError('读取 QQ 收藏超时，请稍后重试。')
        finally:
            if not future.done():
                future.cancel()
        if not isinstance(rows, list) or len(rows) > qq_emoji.MAX_ITEMS:
            raise ValueError('QQ 收藏列表格式或大小不受支持。')
        if any(not isinstance(url, str) or not url or len(url) > 8192 for url in rows):
            raise ValueError('QQ 收藏列表包含无效图片地址。')
        return list(dict.fromkeys(rows))


class _Stopped(Exception):
    pass


def _safe_url(url: str) -> str:
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or '').lower()
        if (parsed.scheme not in ('http', 'https') or parsed.username or parsed.password
                or parsed.port not in (None, 80, 443) or parsed.fragment
                or any(ord(char) < 33 or char == chr(92) for char in url)
                or not any(host == domain or host.endswith('.' + domain)
                           for domain in ('qq.com', 'qq.com.cn', 'qpic.cn', 'gtimg.cn'))):
            raise ValueError()
        # QQ may return historical HTTP URLs; authenticate the CDN over TLS.
        return urlunsplit(('https', host, parsed.path, parsed.query, ''))
    except ValueError:
        raise ValueError('收藏图片地址不受支持。') from None


def _download(client, url: str, check, budget: list[int]) -> bytes:
    deadline = time.monotonic() + 20
    for _ in range(4):
        check()
        url = _safe_url(url)
        with client.stream('GET', url) as response:
            if response.is_redirect:
                location = response.headers.get('location', '')
                if not location:
                    raise ValueError('收藏图片跳转无效。')
                url = urljoin(url, location)
                continue
            if response.status_code != 200:
                raise ValueError('收藏图片暂时无法下载。')
            length = response.headers.get('content-length', '')
            if length.isdigit() and int(length) > qq_emoji.MAX_IMPORT_BYTES:
                raise ValueError('收藏图片超过 8 MB。')
            data = bytearray()
            for chunk in response.iter_bytes(chunk_size=65536):
                check()
                if time.monotonic() > deadline:
                    raise ValueError('收藏图片下载超时。')
                budget[0] -= len(chunk)
                if budget[0] < 0:
                    raise _Stopped('已达到本次 64 MB 下载上限。')
                data.extend(chunk)
                if len(data) > qq_emoji.MAX_IMPORT_BYTES:
                    raise ValueError('收藏图片超过 8 MB。')
            if not data:
                raise ValueError('收藏图片内容为空。')
            return bytes(data)
    raise ValueError('收藏图片跳转次数过多。')


def sync_favorites(source: FavoriteEmojiSource, should_stop=lambda: False) -> dict:
    """Bounded, cancellable worker; no URLs or credentials enter results/catalog."""
    import httpx
    if not source.gate.acquire(blocking=False):
        raise ValueError('收藏表情正在同步，请等待当前操作结束。')
    result = {'total': 0, 'processed': 0, 'imported': 0, 'duplicates': 0, 'failed': 0,
              'remaining': 0, 'note': '', 'errors': []}
    deadline = time.monotonic() + MAX_SYNC_SECONDS
    budget = [MAX_DOWNLOAD_BYTES]

    def check():
        if should_stop():
            raise _Stopped('已停止同步，已导入的表情保留。')
        if not source.available():
            raise _Stopped('QQ 连接或账号已变化，已停止同步；已导入的表情保留。')
        if time.monotonic() >= deadline:
            raise _Stopped('已达到本次 120 秒同步时限。')

    try:
        check()
        qq_emoji.snapshot()  # Fail before network requests if the catalog is corrupt.
        urls = source.fetch(should_stop)
        result['total'] = len(urls)
        check()
        with httpx.Client(timeout=httpx.Timeout(5, connect=4), follow_redirects=False) as client:
            for index, url in enumerate(urls):
                check()
                try:
                    payload = _download(client, url, check, budget)
                    check()
                    saved = qq_emoji.import_image(payload, f'QQ 收藏 {index + 1}')
                    result['duplicates' if saved['duplicate'] else 'imported'] += 1
                except (ValueError, OSError, httpx.HTTPError):
                    result['failed'] += 1
                    if len(result['errors']) < 3:
                        result['errors'].append(f'第 {index + 1} 张未导入：下载失败、图片不受支持或表情库已满。')
                result['processed'] += 1
        if not urls:
            result['note'] = '当前机器人账号没有返回收藏表情；可先在 QQ 中打开收藏列表后重试。'
    except _Stopped as exc:
        result['note'] = str(exc)
    finally:
        source.gate.release()
    result['remaining'] = result['total'] - result['processed']
    return result
