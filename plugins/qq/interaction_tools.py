"""Live QQ interactive actions: safe self-message recall (delete_msg) and poke back."""
from __future__ import annotations

import asyncio
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import contextmanager
import json
import re
import threading
import time
from typing import Any

from personai.config import get_personai_dir
from personai.tools.capabilities import ToolCapabilities
from personai.tools.types import ToolResult, ToolSpec

_lock = threading.RLock()
_clients: dict[tuple[str, str], "QQInteractionClient"] = {}

_GROUP_WS_RE = re.compile(r"qq:group:([1-9][0-9]{4,19}):([1-9][0-9]{4,19})")
_PRIVATE_WS_RE = re.compile(r"qq:([1-9][0-9]{4,19}):([1-9][0-9]{4,19})")


def _key(bot_id: str) -> tuple[str, str]:
    return str(get_personai_dir().resolve()), bot_id


def current_interaction_client(bot_id: str) -> "QQInteractionClient | None":
    with _lock:
        return _clients.get(_key(bot_id))


@contextmanager
def bind_interactions(client: "QQInteractionClient"):
    key = _key(client.bot_id)
    with _lock:
        _clients[key] = client
    try:
        yield client
    finally:
        with _lock:
            if _clients.get(key) is client:
                _clients.pop(key)
        client.close()


class QQInteractionClient:
    """Thread-safe bridge to OneBot v11 poke & delete_msg actions."""

    POKE_COOLDOWN_SECONDS = 15.0

    def __init__(self, channel, settings, store, loop) -> None:
        self.bot_id = settings.bot_id
        self.allowed_groups = frozenset(settings.group_ids)
        self.allowed_peers = frozenset(settings.allowed_peers)
        self._channel = channel
        self._store = store
        self._loop = loop
        self._closed = False
        self._gate = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()
        self._last_poke: dict[str, float] = {}

    def close(self) -> None:
        self._closed = True
        for task in tuple(self._tasks):
            task.cancel()

    def update_settings(self, settings) -> None:
        if settings.bot_id == self.bot_id:
            self.allowed_groups = frozenset(settings.group_ids)
            self.allowed_peers = frozenset(settings.allowed_peers)

    def _run_sync(self, coro, *, timeout_s: float = 7.0, should_stop=lambda: False):
        if self._closed or not self._loop.is_running() or should_stop():
            coro.close()
            raise ValueError("QQ 连接当前不可用或本轮已取消")
        try:
            if asyncio.get_running_loop() is self._loop:
                coro.close()
                raise ValueError("QQ 互动工具需在工作线程中调用")
        except RuntimeError:
            pass
        try:
            future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        except RuntimeError:
            coro.close()
            raise ValueError("QQ 连接已关闭") from None
        deadline = time.monotonic() + timeout_s
        try:
            while not self._closed and not should_stop() and time.monotonic() < deadline:
                try:
                    return future.result(timeout=0.1)
                except FutureTimeout:
                    continue
            raise ValueError("QQ 互动操作超时或已取消")
        finally:
            if not future.done():
                future.cancel()

    async def _delete_msg(self, message_id: str) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        try:
            async with self._gate:
                if self._closed:
                    raise ValueError("QQ 连接已关闭")
                await self._channel.call_any("delete_msg", {"message_id": int(message_id)}, timeout=6)
        finally:
            if task is not None:
                self._tasks.discard(task)

    async def _poke(self, user_id: str, *, group_id: str = "") -> str:
        from .onebot_v11 import OneBotV11Error

        target_key = f"{group_id}:{user_id}"
        now = time.monotonic()
        if now - self._last_poke.get(target_key, 0.0) < self.POKE_COOLDOWN_SECONDS:
            raise ValueError("刚刚才戳过对方，等几秒再戳吧")
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        try:
            async with self._gate:
                if self._closed:
                    raise ValueError("QQ 连接已关闭")
                if group_id:
                    attempts = (
                        ("group_poke", {"group_id": int(group_id), "user_id": int(user_id)}),
                        ("send_poke", {"group_id": int(group_id), "user_id": int(user_id)}),
                    )
                else:
                    attempts = (
                        ("friend_poke", {"user_id": int(user_id)}),
                        ("send_poke", {"user_id": int(user_id)}),
                    )
                last_exc: Exception | None = None
                for action, params in attempts:
                    try:
                        await self._channel.call_any(action, params, timeout=6)
                        self._last_poke[target_key] = time.monotonic()
                        return action
                    except OneBotV11Error as exc:
                        last_exc = exc
                        continue
                raise ValueError("当前 NapCat/OneBot 接入端暂不支持戳一戳接口") from last_exc
        finally:
            if task is not None:
                self._tasks.discard(task)

    def recall_recent(
        self,
        peer_id: str,
        *,
        count: int = 1,
        max_age_seconds: float = 120.0,
        should_stop=lambda: False,
    ) -> list[str]:
        """Recall 1..count of the bot's own most recently sent messages in peer_id."""
        rows = self._store.recent_sent_receipts(
            self.bot_id,
            peer_id,
            limit=max(1, min(int(count), 4)),
            max_age_seconds=max_age_seconds,
        )
        if not rows:
            raise ValueError("当前对话近 2 分钟内没有可撤回的机器人已发消息")
        recalled: list[str] = []
        for row in rows:
            mid = str(row["receipt_id"] or "").strip()
            if not mid:
                continue
            self._run_sync(self._delete_msg(mid), should_stop=should_stop)
            self._store.mark_recalled(int(row["seq"]))
            recalled.append(mid)
        if not recalled:
            raise ValueError("未找到可撤回的有效消息回执")
        return recalled

    def poke(self, user_id: str, *, group_id: str = "", should_stop=lambda: False) -> str:
        if group_id and group_id not in self.allowed_groups:
            raise ValueError("该群不在白名单内，无法戳一戳")
        if not group_id and user_id not in self.allowed_peers:
            raise ValueError("该用户不在私聊白名单内，无法戳一戳")
        return self._run_sync(self._poke(user_id, group_id=group_id), should_stop=should_stop)


def _session_scope(session_id: str) -> tuple[str, str, str]:
    """Return (kind, bot_id, target_id) for current session: ('group'|'private'|'local', bot, id)."""
    from personai.agent import sessions

    session = sessions.get_session(session_id) or {}
    ws = str(session.get("workspace_id") or "")
    m_group = _GROUP_WS_RE.fullmatch(ws)
    if m_group:
        return "group", m_group.group(1), m_group.group(2)
    m_priv = _PRIVATE_WS_RE.fullmatch(ws)
    if m_priv:
        return "private", m_priv.group(1), m_priv.group(2)
    return "local", "", ""


def _owner_or_local(session_id: str) -> bool:
    from .group_history import _is_owner_or_local_session

    return _is_owner_or_local_session(session_id)


def tool_recall_message(args: dict[str, Any]) -> ToolResult:
    from personai.agent import tool_context
    from .channel import load_qq_settings, qq_id

    try:
        if not isinstance(args, dict) or set(args) - {"count", "group_id"}:
            raise ValueError("参数仅支持 count（撤回条数 1-3）和可选 group_id（仅主人跨群撤回）")
        count = args.get("count", 1)
        if type(count) is not int or not 1 <= count <= 3:
            raise ValueError("count 必须为 1～3 之间的整数")
        raw_group = str(args.get("group_id") or "").strip()

        sid, _ = tool_context.current()
        settings = load_qq_settings(with_token=False)
        if not settings.enabled:
            raise ValueError("QQ 接入未启用，无法撤回消息")

        scope_kind, bot_id, scope_target = _session_scope(sid)
        if scope_kind == "group":
            if bot_id != settings.bot_id or scope_target not in settings.group_ids:
                raise ValueError("当前群未开启撤回权限")
            if raw_group and raw_group != scope_target:
                raise ValueError("群聊会话中只能撤回本群自己发出的消息")
            peer_id = f"group:{scope_target}"
        elif scope_kind == "private":
            if bot_id != settings.bot_id:
                raise ValueError("当前 QQ 会话账号不匹配")
            if raw_group:
                if not _owner_or_local(sid):
                    raise ValueError("仅主人可指定群号撤回消息")
                gid = qq_id(raw_group)
                if not gid or gid not in settings.group_ids:
                    raise ValueError("指定群号不在白名单中")
                peer_id = f"group:{gid}"
            else:
                peer_id = scope_target
        else:
            if not _owner_or_local(sid):
                raise ValueError("当前会话无权撤回 QQ 消息")
            if raw_group:
                gid = qq_id(raw_group)
                if not gid or gid not in settings.group_ids:
                    raise ValueError("指定群号不在白名单中")
                peer_id = f"group:{gid}"
            elif settings.owner_id:
                peer_id = settings.owner_id
            else:
                raise ValueError("请指定要撤回的群号或先配置主人 QQ 号")

        client = current_interaction_client(settings.bot_id)
        if client is None:
            raise ValueError("QQ 当前未连接，暂时无法撤回消息")
        ctx = tool_context.optional_current()
        recalled = client.recall_recent(peer_id, count=count, should_stop=ctx[2])
        return ToolResult(
            True,
            json.dumps(
                {
                    "ok": True,
                    "peer": peer_id,
                    "recalledCount": len(recalled),
                    "messageIds": recalled,
                },
                ensure_ascii=False,
            ),
        )
    except ValueError as exc:
        return ToolResult(False, "", str(exc))
    except Exception:
        return ToolResult(False, "", "撤回消息失败，可能已超过 QQ 的 2 分钟撤回时限。")


def tool_poke_user(args: dict[str, Any]) -> ToolResult:
    from personai.agent import tool_context
    from .channel import load_qq_settings, qq_id

    try:
        if not isinstance(args, dict) or set(args) - {"user_id"}:
            raise ValueError("参数仅支持 user_id（对方 QQ 号）")
        sid, _ = tool_context.current()
        settings = load_qq_settings(with_token=False)
        if not settings.enabled:
            raise ValueError("QQ 接入未启用，无法戳一戳")

        scope_kind, bot_id, scope_target = _session_scope(sid)
        raw_user = str(args.get("user_id") or "").strip()
        if scope_kind == "group":
            if bot_id != settings.bot_id or scope_target not in settings.group_ids:
                raise ValueError("当前群未授权戳一戳")
            target_uid = qq_id(raw_user)
            if not target_uid or target_uid == settings.bot_id:
                raise ValueError("在群里戳一戳需要提供有效的群友 QQ 号（不能戳自己）")
            group_id = scope_target
        elif scope_kind == "private":
            if bot_id != settings.bot_id:
                raise ValueError("当前 QQ 会话账号不匹配")
            target_uid = scope_target
            if raw_user and qq_id(raw_user) != target_uid:
                raise ValueError("私聊会话中只能戳当前聊天对象")
            group_id = ""
        else:
            raise ValueError("戳一戳仅可在 QQ 私聊或群聊会话中使用")

        client = current_interaction_client(settings.bot_id)
        if client is None:
            raise ValueError("QQ 当前未连接，暂时无法戳一戳")
        ctx = tool_context.optional_current()
        action = client.poke(target_uid, group_id=group_id, should_stop=ctx[2])
        return ToolResult(
            True,
            json.dumps(
                {"ok": True, "action": action, "userId": target_uid, "groupId": group_id},
                ensure_ascii=False,
            ),
        )
    except ValueError as exc:
        return ToolResult(False, "", str(exc))
    except Exception:
        return ToolResult(False, "", "戳一戳发送失败，请稍后再试。")


def recall_message_spec() -> ToolSpec:
    return ToolSpec(
        capabilities=ToolCapabilities(data=("qq.send",), network=True),
        name="recall_message",
        description=(
            "撤回机器人自己刚在当前 QQ 对话（或主人指定的白名单群）中发出的最近 1～3 条消息（仅限 2 分钟内，且只能撤回机器人自己的消息）。"
            "当用户说“撤回上一条”“发错了快撤回”时调用。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "count": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 3,
                    "description": "要撤回的最近消息条数，默认 1（若上一轮拆成了多条短句，可传 2 或 3 一并撤回）",
                },
                "group_id": {
                    "type": "string",
                    "description": "可选，仅主人私聊或电脑端需要跨群撤回某白名单群刚发错的消息时填写",
                },
            },
            "additionalProperties": False,
        },
        handler=tool_recall_message,
    )


def poke_user_spec() -> ToolSpec:
    return ToolSpec(
        capabilities=ToolCapabilities(data=("qq.send",), network=True),
        name="poke_user",
        description=(
            "在当前 QQ 私聊或群聊里戳一戳对方头像（适合被对方戳了之后回戳、或俏皮互动）。"
            "群聊时需传入对方 QQ 号 user_id；私聊时自动戳当前聊天对象。带冷却防刷屏。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "user_id": {
                    "type": "string",
                    "description": "目标用户的 QQ 号（群聊必填，私聊可留空自动戳对方）",
                },
            },
            "additionalProperties": False,
        },
        handler=tool_poke_user,
    )
