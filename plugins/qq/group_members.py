"""Read-only member directory bound to a live, authenticated OneBot connection."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import contextmanager
import threading
import time

from .members import GroupMember
from personai.config import get_personai_dir

_lock = threading.RLock()
_directories: dict[tuple[str, str], 'GroupMemberDirectory'] = {}


def _key(bot_id: str) -> tuple[str, str]:
    return str(get_personai_dir().resolve()), bot_id


def current_directory(bot_id: str) -> GroupMemberDirectory | None:
    with _lock:
        return _directories.get(_key(bot_id))


@contextmanager
def bind_directory(directory: GroupMemberDirectory):
    key = _key(directory.bot_id)
    with _lock:
        _directories[key] = directory
    try:
        yield directory
    finally:
        with _lock:
            if _directories.get(key) is directory:
                _directories.pop(key)
        directory.close()


class GroupMemberDirectory:
    CACHE_SECONDS = 60
    MAX_MEMBERS = 10000

    def __init__(self, channel, settings, loop):
        self.bot_id = settings.bot_id
        self.allowed_groups = frozenset(settings.group_ids)
        self._channel, self._loop = channel, loop
        self._closed = False
        self._cache = OrderedDict()
        self._gate = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()

    def close(self) -> None:
        self._closed = True
        self._cache.clear()
        for task in tuple(self._tasks):
            task.cancel()

    def update_settings(self, settings) -> None:
        if settings.bot_id == self.bot_id:
            self.allowed_groups = frozenset(settings.group_ids)

    async def _members(self, group_id: str) -> tuple[tuple[GroupMember, ...], int]:
        if self._closed or group_id not in self.allowed_groups:
            raise ValueError('QQ 群连接不可用或该群未启用')
        task = asyncio.current_task()
        self._tasks.add(task)
        try:
            async with self._gate:
                if self._closed:
                    raise ValueError('QQ 群连接已关闭')
                cached = self._cache.get(group_id)
                if cached and time.monotonic() - cached[0] < self.CACHE_SECONDS:
                    return cached[1], int(time.monotonic() - cached[0])
                raw = await self._channel.call_list('get_group_member_list',
                    {'group_id': int(group_id)}, timeout=5)
                if not isinstance(raw, list) or len(raw) > self.MAX_MEMBERS:
                    raise ValueError('群成员列表格式或大小不受支持')
                members = {}
                for item in raw:
                    member = GroupMember.from_payload(item, group_id=group_id)
                    if member is not None:
                        members[member.user_id] = member
                if raw and not members:
                    raise ValueError('群成员列表未通过归属校验')
                result = tuple(members.values())
                self._cache[group_id] = (time.monotonic(), result)
                self._cache.move_to_end(group_id)
                while len(self._cache) > 32:
                    self._cache.popitem(last=False)
                return result, 0
        finally:
            self._tasks.discard(task)

    def members(self, group_id: str, *, should_stop=lambda: False) -> tuple[tuple[GroupMember, ...], int]:
        """Bridge a runtime worker into the socket loop; cancellation is bounded."""
        if (self._closed or not self._loop.is_running() or group_id not in self.allowed_groups
                or should_stop()):
            raise ValueError('QQ 群连接不可用或本轮已取消')
        try:
            if asyncio.get_running_loop() is self._loop:
                raise ValueError('成员查询需要在运行工作线程中执行')
        except RuntimeError:
            pass
        work = self._members(group_id)
        try:
            future = asyncio.run_coroutine_threadsafe(work, self._loop)
        except RuntimeError:
            work.close()
            raise ValueError('QQ 群连接已关闭') from None
        deadline = time.monotonic() + 6
        try:
            while not self._closed and not should_stop() and time.monotonic() < deadline:
                try:
                    return future.result(timeout=.1)
                except FutureTimeout:
                    continue
            raise ValueError('群成员查询已取消或超时')
        finally:
            if not future.done():
                future.cancel()
