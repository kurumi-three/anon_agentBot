"""Private and group OneBot routing into the existing desktop assistant.

No Qt or model implementation. The channel database stores only
bindings, deduplication receipts and delivery state; AgentHost owns chat history.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import sqlite3
import threading
import time
from collections import defaultdict, deque
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from traceback import walk_tb
from urllib.parse import urlsplit

from personai.channels.conversation_bridge import ConversationBridge, ConversationEvents
from personai.channels.qq_text import to_qq_text
from personai.channels.qq_members import GroupMember
from personai.channels.route_manager import SessionScopeMismatch
from personai.attachments.store import LIMITS
from personai.common.log import get_logger
from personai.config import atomic_write_json, get_personai_dir, load_json_guarded
from personai.common.secret_store import SecretStoreError, protect_secret, unprotect_secret
from personai.common.storage import json_transaction


_log = get_logger("qq_channel")
GROUP_DEFAULT_TOOLS = ("web_search", "recall_memory", "get_group_members")
GROUP_SAFE_TOOLS = frozenset((*GROUP_DEFAULT_TOOLS, "send_emoji"))


def qq_id(value: object) -> str:
    text = str(value).strip()
    return text if re.fullmatch(r"[1-9][0-9]{4,19}", text) else ""


@dataclass(frozen=True)
class QQSettings:
    enabled: bool = False
    url: str = "ws://127.0.0.1:3001"
    bot_id: str = ""
    owner_id: str = ""
    token: str = field(default="", repr=False)
    # 允许私聊机器人号的其它 QQ 号：各自独立会话，不共享主人的记忆
    # （只看得到自己聊过的内容）。QQ 号逗号分隔。
    friend_ids: tuple[str, ...] = ()
    # 好友可用的安全工具白名单（按工具名）：联网检索/记忆等不碰本地
    # 文件系统的能力。文件/命令/自动化类工具无论何时都不对好友开放。
    friend_tools: tuple[str, ...] = ()
    group_ids: tuple[str, ...] = ()
    group_tools: tuple[str, ...] = GROUP_DEFAULT_TOOLS
    group_at_only: bool = True
    group_cooldown_seconds: int = 3
    emoji_enabled: bool = False
    # The owner's private-chat tier (decision 0012): "read-only" or "full".
    # Set on the computer only; QQ has no command to change it.
    owner_access: str = "read-only"

    @property
    def allowed_peers(self) -> tuple[str, ...]:
        """全部允许的发送方：主人 + 好友白名单（去重，不含机器人自己）。"""
        peers = [self.owner_id, *(pid for pid in self.friend_ids if pid and pid != self.owner_id)]
        return tuple(dict.fromkeys(p for p in peers if p and p != self.bot_id))

    def validate(self) -> None:
        parsed = None
        try:
            parsed = urlsplit(self.url)
            loopback = parsed.hostname == "localhost" or ipaddress.ip_address(parsed.hostname or "").is_loopback
            port = parsed.port
        except ValueError:
            loopback, port = False, None
        if (not loopback or parsed is None or parsed.scheme not in {"ws", "wss"} or not port
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise ValueError("WebSocket 地址须为本机 ws://127.0.0.1:端口，不允许 URL 中携带口令。")
        if not qq_id(self.bot_id) or not qq_id(self.owner_id) or self.bot_id == self.owner_id:
            raise ValueError("请填写不同的机器人 QQ 号和你的 QQ 号。")
        if not 16 <= len(self.token) <= 1024 or any(ord(c) < 33 or ord(c) > 126 for c in self.token):
            raise ValueError("Access Token 须为 16～1024 位无空格的 ASCII 字符，与 NapCat 配置一致。")


def _parse_friend_ids(raw: object) -> tuple[str, ...]:
    """配置里的好友白名单：逗号/换行分隔的 QQ 号，去重去空。"""
    if isinstance(raw, (list, tuple)):
        items = [str(x) for x in raw]
    else:
        items = re.split(r"[,\n，]", str(raw or ""))
    seen: list[str] = []
    for item in items:
        pid = qq_id(item)
        if pid and pid not in seen:
            seen.append(pid)
    return tuple(seen)


def _parse_name_list(raw: object) -> tuple[str, ...]:
    """工具名列表：逗号/换行分隔，去重去空。"""
    if isinstance(raw, (list, tuple)):
        items = [str(x) for x in raw]
    else:
        items = re.split(r"[,\n，]", str(raw or ""))
    seen: list[str] = []
    for item in items:
        name = item.strip()
        if name and name not in seen:
            seen.append(name)
    return tuple(seen)


def _parse_cooldown(value: object) -> int:
    try:
        return max(0, min(30, int(value)))
    except (TypeError, ValueError, OverflowError):
        return 3


def load_qq_settings(*, with_token: bool = True) -> QQSettings:
    raw = load_json_guarded(get_personai_dir() / "qq-channel.json", {})
    raw = raw if isinstance(raw, dict) else {}
    token = ""
    if with_token:
        token = os.environ.get("PERSONAI_QQ_ACCESS_TOKEN", "")
        if not token and raw.get("tokenProtected"):
            token = unprotect_secret(str(raw["tokenProtected"]))
    return QQSettings(raw.get("enabled") is True, str(raw.get("url") or QQSettings.url),
                      str(raw.get("botId") or ""), str(raw.get("ownerId") or ""), token,
                      _parse_friend_ids(raw.get("friendIds")),
                      _parse_name_list(raw.get("friendTools")),
                      _parse_friend_ids(raw.get("groupIds")),
                      tuple(name for name in _parse_name_list(raw.get("groupTools"))
                            if name in GROUP_SAFE_TOOLS) if "groupTools" in raw else GROUP_DEFAULT_TOOLS,
                      raw.get("groupAtOnly") is not False,
                      _parse_cooldown(raw.get("groupCooldownSeconds", 3)),
                      raw.get("emojiEnabled") is True,
                      "full" if raw.get("ownerAccess") == "full" else "read-only")


def save_qq_settings(settings: QQSettings, *, new_token: str = "") -> None:
    with json_transaction(get_personai_dir() / 'qq-channel.json'):
        before = load_qq_settings(with_token=False)
        _save_qq_settings(settings, new_token=new_token)
    # Decision 0012: leaving the full tier, or changing who the owner or bot
    # is, withdraws what the full tier handed out to the previous accounts.
    after = load_qq_settings(with_token=False)
    if before.owner_access == "full" and (
            after.owner_access != "full" or not after.enabled
            or (after.bot_id, after.owner_id) != (before.bot_id, before.owner_id)):
        import importlib
        try:
            importlib.import_module('personai.channels.qq_owner_access').revoke_owner_full_access(
                before.bot_id, before.owner_id)
        except Exception:  # noqa: BLE001 - the recheck at execution still refuses
            _log.warning('收回 QQ 主人完整权限时出错；执行前的再次检查仍会拒绝旧授权', exc_info=True)


def _save_qq_settings(settings: QQSettings, *, new_token: str = "") -> None:
    path = get_personai_dir() / "qq-channel.json"
    raw = load_json_guarded(path, {})
    raw = raw if isinstance(raw, dict) else {}
    # Blank password field retains the existing credential. Never render it in UI.
    token = new_token or (load_qq_settings().token if settings.enabled else "")
    effective = QQSettings(settings.enabled, settings.url.strip(), settings.bot_id.strip(),
                           settings.owner_id.strip(), token, _parse_friend_ids(settings.friend_ids),
                           _parse_name_list(settings.friend_tools),
                           _parse_friend_ids(settings.group_ids),
                           tuple(name for name in _parse_name_list(settings.group_tools)
                                 if name in GROUP_SAFE_TOOLS),
                           settings.group_at_only,
                           _parse_cooldown(settings.group_cooldown_seconds), settings.emoji_enabled,
                           "full" if settings.owner_access == "full" else "read-only")
    if settings.enabled:
        effective.validate()
    protected = str(raw.get("tokenProtected") or "")
    if new_token:
        if os.name != "nt":
            raise SecretStoreError("此平台请用 PERSONAI_QQ_ACCESS_TOKEN 环境变量提供口令，输入框留空。")
        protected = protect_secret(new_token)
    atomic_write_json(path, {**raw, "schemaVersion": 1, "enabled": settings.enabled,
        "url": effective.url, "botId": effective.bot_id, "ownerId": effective.owner_id,
        "friendIds": list(effective.friend_ids),
        "friendTools": list(effective.friend_tools),
        "groupIds": list(effective.group_ids),
        "groupTools": list(effective.group_tools),
        "groupAtOnly": effective.group_at_only,
        "groupCooldownSeconds": effective.group_cooldown_seconds,
        "emojiEnabled": effective.emoji_enabled,
        "ownerAccess": effective.owner_access,
        "tokenProtected": protected})


@dataclass(frozen=True)
class PrivateMessage:
    bot_id: str
    peer_id: str
    message_id: str
    text: str
    unsupported: bool = False
    # OneBot image 段的 url（有图消息才非空）；下载与入库在 handle 里做，
    # 解析层只负责把引用带出来，失败不影响文字部分。
    image_urls: tuple[str, ...] = ()
    group_id: str = ""
    sender_id: str = ""
    reply_id: str = ""
    image_error: str = ""
    sender_info: GroupMember | None = None

    @property
    def key(self) -> str:
        return hashlib.sha256(f"{self.bot_id}:{self.peer_id}:{self.message_id}".encode()).hexdigest()

    @property
    def is_group(self) -> bool:
        return bool(self.group_id)


def _reply_id(body: object) -> str:
    if isinstance(body, list):
        for segment in body:
            if (isinstance(segment, dict) and segment.get('type') == 'reply'
                    and isinstance(segment.get('data'), dict)):
                value = str(segment['data'].get('id', ''))
                if re.fullmatch(r'-?[0-9]{1,30}', value):
                    return value
    return ''


def parse_private_message(event: object, settings: QQSettings) -> PrivateMessage | None:
    if not isinstance(event, dict) or event.get("post_type") != "message" or event.get("message_type") != "private":
        return None
    bot, peer = qq_id(event.get("self_id")), qq_id(event.get("user_id"))
    if bot != settings.bot_id or peer not in settings.allowed_peers or peer == bot:
        return None
    # Ignore ancient queued commands after long downtime. Dedup receipts retain
    # 30 days, so expired receipts cannot turn old deliveries into new tool runs.
    if 'time' in event:
        stamp = event['time']
        if not isinstance(stamp, (int, float)) or not time.time() - 86400 <= stamp <= time.time() + 300:
            return None
    message_id = str(event.get("message_id", ""))
    if not re.fullmatch(r"-?[0-9]{1,30}", message_id):
        return None
    body = event.get("message")
    unsupported = False
    image_urls: list[str] = []
    if isinstance(body, str):
        # CQ payloads aren't text or executable instructions. Ask for plain text.
        unsupported = "[CQ:" in body
        text = body
    elif isinstance(body, list):
        chunks = []
        for segment in body:
            if not isinstance(segment, dict):
                unsupported = True
                continue
            if segment.get("type") == "text" and isinstance(segment.get("data"), dict):
                value = segment["data"].get("text")
                if isinstance(value, str):
                    chunks.append(value)
                else:
                    unsupported = True
            elif segment.get("type") == "image" and isinstance(segment.get("data"), dict):
                # OneBot v11 图片段：data.url 是接入端（NapCat）给出的可下载
                # 地址。只收 https/http，文件路径形式（file://）不碰。
                url = segment["data"].get("url") or segment["data"].get("https")
                if isinstance(url, str) and url.startswith(("http://", "https://")):
                    image_urls.append(url)
                else:
                    unsupported = True
            elif segment.get("type") != "reply":
                unsupported = True
        text = "".join(chunks)
    else:
        return None
    return PrivateMessage(bot, peer, message_id, text.strip(), unsupported,
                          tuple(image_urls[:_MAX_IMAGES_PER_MESSAGE]), reply_id=_reply_id(body))


def parse_group_message(event: object, settings: QQSettings, *, address_required: bool = True) -> PrivateMessage | None:
    """Parse an explicitly addressed group message from an approved group.

    address_required=False 时返回未 @ 机器人的消息（供路由器缓存图片用），
    但白名单/发送方校验、时间窗、消息 ID 校验全部照常——缓存图片也不能
    绕过「这个群允许接入」的门槛。
    """
    if (not isinstance(event, dict) or event.get("post_type") != "message"
            or event.get("message_type") != "group"):
        return None
    bot = qq_id(event.get("self_id"))
    group = qq_id(event.get("group_id"))
    sender = qq_id(event.get("user_id"))
    if bot != settings.bot_id or not group or group not in settings.group_ids or not sender or sender == bot:
        return None
    if 'time' in event:
        stamp = event['time']
        if not isinstance(stamp, (int, float)) or not time.time() - 86400 <= stamp <= time.time() + 300:
            return None
    message_id = str(event.get("message_id", ""))
    if not re.fullmatch(r"-?[0-9]{1,30}", message_id):
        return None

    body = event.get("message")
    mentioned = False
    unsupported = False
    image_urls: list[str] = []
    if isinstance(body, str):
        at_pattern = re.compile(r"\[CQ:at,qq=" + re.escape(bot) + r"(?:,name=[^\]]*)?\]")
        mentioned = bool(at_pattern.search(body))
        text = at_pattern.sub("", body)
        if "[CQ:" in text:
            unsupported = True
    elif isinstance(body, list):
        chunks = []
        for segment in body:
            if not isinstance(segment, dict):
                unsupported = True
                continue
            kind = segment.get("type")
            data = segment.get("data")
            if kind == "text" and isinstance(data, dict) and isinstance(data.get("text"), str):
                chunks.append(data["text"])
            elif kind == "at" and isinstance(data, dict):
                if qq_id(data.get("qq")) == bot:
                    mentioned = True
                elif qq_id(data.get('qq')):
                    chunks.append('@' + qq_id(data['qq']) + ' ')
                elif data.get('qq') == 'all':
                    chunks.append('@全体成员 ')
            elif kind == "image" and isinstance(data, dict):
                url = data.get("url") or data.get("https")
                if isinstance(url, str) and url.startswith(("http://", "https://")):
                    image_urls.append(url)
                else:
                    unsupported = True
            elif kind != "reply":
                unsupported = True
        text = "".join(chunks)
    else:
        return None
    if address_required and settings.group_at_only and not mentioned:
        return None
    peer = f"group:{group}"
    return PrivateMessage(bot, peer, message_id, text.strip(), unsupported,
                          tuple(image_urls[:_MAX_IMAGES_PER_MESSAGE]), group, sender, _reply_id(body),
                          sender_info=GroupMember.from_payload(event.get('sender'), user_id=sender))


def with_quoted_images(message: PrivateMessage, quoted: object) -> PrivateMessage:
    """Accept images only from a verified reply in the same QQ conversation."""
    failure = '未能读取你引用的消息，请将图片和问题一起重新发送。'
    if not message.reply_id or not isinstance(quoted, dict) or str(quoted.get('message_id', '')) != message.reply_id:
        return replace(message, image_error=failure)
    if 'self_id' in quoted and qq_id(quoted['self_id']) != message.bot_id:
        return replace(message, image_error=failure)
    body = quoted.get('message')
    if not isinstance(body, list):
        return replace(message, image_error=failure)
    if not any(isinstance(segment, dict) and segment.get('type') == 'image' for segment in body):
        # Ordinary replies (including the bot's own private text) keep their
        # existing behavior: use only this message, copy no quoted content.
        return message
    if message.is_group:
        matches = (quoted.get('message_type') == 'group'
                   and qq_id(quoted.get('group_id')) == message.group_id)
    else:
        sender = quoted.get('sender')
        sender = sender if isinstance(sender, dict) else {}
        matches = (quoted.get('message_type') == 'private'
                   and qq_id(quoted.get('user_id') or sender.get('user_id')) == message.peer_id)
    if not matches:
        return replace(message, image_error=failure)
    urls = []
    for segment in body:
        if not isinstance(segment, dict) or segment.get('type') != 'image':
            continue
        data = segment.get('data')
        url = (data.get('url') or data.get('https')) if isinstance(data, dict) else None
        if not isinstance(url, str) or not url.startswith(('http://', 'https://')):
            return replace(message, image_error='引用图片没有可用的下载地址，请重新发送原图。')
        urls.append(url)
    # Never carry another sender's text, commands, files or nested replies over.
    # Downloads still use the existing QQ image URL and attachment policy.
    return replace(message, image_urls=tuple(dict.fromkeys(urls))[:_MAX_IMAGES_PER_MESSAGE])


class QQStore:
    """Fail closed on duplicate ingress; never replay an ambiguous tool run/send."""
    def __init__(self, path: Path | None = None):
        self.path = path or get_personai_dir() / "qq-channel.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self.connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS bindings (
                    bot TEXT NOT NULL, peer TEXT NOT NULL, session TEXT NOT NULL,
                    PRIMARY KEY(bot, peer));
                CREATE TABLE IF NOT EXISTS inbox (
                    id TEXT PRIMARY KEY, bot TEXT NOT NULL, peer TEXT NOT NULL,
                    state TEXT NOT NULL, session TEXT NOT NULL DEFAULT '',
                    turn TEXT NOT NULL DEFAULT '', created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS outbox (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
                    bot TEXT NOT NULL, peer TEXT NOT NULL, content TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'pending', created REAL NOT NULL,
                    reply_to TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS group_cooldowns (
                    group_id TEXT PRIMARY KEY, last_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS approvals (
                    outbox_id TEXT PRIMARY KEY, bot TEXT NOT NULL, peer TEXT NOT NULL,
                    session TEXT NOT NULL, turn TEXT NOT NULL, interaction TEXT NOT NULL,
                    created REAL NOT NULL, expires REAL NOT NULL,
                    state TEXT NOT NULL DEFAULT 'waiting');
                CREATE INDEX IF NOT EXISTS qq_outbox_pending ON outbox(bot,peer,state,seq);
            """)
            columns = {row[1] for row in conn.execute('PRAGMA table_info(outbox)')}
            if 'reply_to' not in columns:
                conn.execute("ALTER TABLE outbox ADD COLUMN reply_to TEXT NOT NULL DEFAULT ''")
            for name, declaration in (('kind', "TEXT NOT NULL DEFAULT 'text'"),
                                      ('payload', "TEXT NOT NULL DEFAULT '{}'"),
                                      ('expires', 'REAL NOT NULL DEFAULT 0'),
                                      ('delivery_detail', "TEXT NOT NULL DEFAULT ''"),
                                      ('receipt_id', "TEXT NOT NULL DEFAULT ''")):
                if name not in columns:
                    conn.execute(f'ALTER TABLE outbox ADD COLUMN {name} {declaration}')

    @contextmanager
    def connect(self):
        with self._lock:
            conn = sqlite3.connect(self.path, timeout=3)
            conn.row_factory = sqlite3.Row
            try:
                with conn:
                    yield conn
            finally:
                conn.close()

    def claim(self, message: PrivateMessage) -> bool:
        with self.connect() as conn:
            return bool(conn.execute("INSERT OR IGNORE INTO inbox(id,bot,peer,state,created) VALUES(?,?,?,'received',?)",
                (message.key, message.bot_id, message.peer_id, time.time())).rowcount)

    def binding(self, bot: str, peer: str) -> str:
        with self.connect() as conn:
            row = conn.execute("SELECT session FROM bindings WHERE bot=? AND peer=?", (bot, peer)).fetchone()
            return str(row[0]) if row else ""

    def bind(self, message: PrivateMessage, session: str) -> None:
        with self.connect() as conn:
            conn.execute("INSERT OR REPLACE INTO bindings VALUES(?,?,?)", (message.bot_id, message.peer_id, session))

    def record(self, key: str, state: str, session: str = "", turn: str = "") -> None:
        with self.connect() as conn:
            conn.execute("UPDATE inbox SET state=?, session=?, turn=? WHERE id=?", (state, session, turn, key))

    def enqueue(self, bot: str, peer: str, key: str, text: str, *, reply_to: str = '') -> None:
        # Bound an individual reply. Full output remains in the canonical history.
        max_chars = 2400 if peer.startswith('group:') else 28000
        if len(text) > max_chars:
            text = text[:max_chars] + "\n（内容较长，已截断。）"
        # QQ 渠道用纯文本模式，无需分段切分
        parts = [text]
        with self.connect() as conn:
            for index, part in enumerate(parts):
                prefix = f"[{index + 1}/{len(parts)}] " if len(parts) > 1 else ""
                conn.execute("INSERT OR IGNORE INTO outbox(id,bot,peer,content,created,reply_to) VALUES(?,?,?,?,?,?)",
                    (f"{key}:{index}", bot, peer, prefix + part, time.time(), reply_to))

    def record_approval(self, outbox_id: str, *, bot: str, peer: str, session: str, turn: str,
                        interaction: str, ttl: float) -> None:
        """Tie an approval message (decision 0012) to the one item it asks about."""
        stamp = time.time()
        with self.connect() as conn:
            conn.execute("INSERT OR IGNORE INTO approvals(outbox_id,bot,peer,session,turn,interaction,created,expires) "
                         "VALUES(?,?,?,?,?,?,?,?)", (outbox_id, bot, peer, session, turn, interaction, stamp, stamp + ttl))

    def approval_for_receipt(self, bot: str, peer: str, receipt: str) -> dict | None:
        """The approval whose sent message carries this QQ receipt id, if any."""
        if not receipt:
            return None
        with self.connect() as conn:
            row = conn.execute(
                "SELECT a.*, o.state AS delivery FROM approvals a JOIN outbox o ON o.id = a.outbox_id "
                "WHERE a.bot=? AND a.peer=? AND o.receipt_id=? AND o.receipt_id <> ''",
                (bot, peer, str(receipt))).fetchone()
            return dict(row) if row else None

    def settle_approval(self, outbox_id: str, state: str, *, only_if: str = 'waiting') -> bool:
        """Move one approval out of 'waiting' exactly once."""
        with self.connect() as conn:
            return bool(conn.execute("UPDATE approvals SET state=? WHERE outbox_id=? AND state=?",
                                     (state, outbox_id, only_if)).rowcount)

    def expire_approvals(self, bot: str, peer: str, state: str = 'revoked') -> int:
        """Every still-waiting approval of this peer stops being answerable."""
        with self.connect() as conn:
            return conn.execute("UPDATE approvals SET state=? WHERE bot=? AND peer=? AND state='waiting'",
                                (state, bot, peer)).rowcount

    def recent_emoji_ids(self, bot: str, peer: str) -> tuple[str, ...]:
        with self.connect() as conn:
            rows = conn.execute("SELECT payload FROM outbox WHERE bot=? AND peer=? AND kind='emoji' "
                                "AND state IN ('pending','sending','sent','uncertain') ORDER BY seq DESC LIMIT 3",
                                (bot, peer)).fetchall()
        return tuple(json.loads(row[0]).get('emojiId', '') for row in rows)

    def enqueue_emoji(self, bot: str, peer: str, session: str, turn: str, asset_id: str) -> str:
        key, stamp = f'emoji:{bot}:{peer}:{turn}', time.time()
        payload = json.dumps({'sessionId': session, 'turnId': turn, 'emojiId': asset_id})
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            existing = conn.execute('SELECT state FROM outbox WHERE id=?', (key,)).fetchone()
            if existing:
                return 'already_' + existing[0]
            if conn.execute("SELECT 1 FROM outbox WHERE bot=? AND peer=? AND kind='emoji' AND created>? LIMIT 1",
                            (bot, peer, stamp - 30)).fetchone():
                raise ValueError('表情发送冷却中，本轮请用文字回答。')
            if conn.execute("SELECT COUNT(*) FROM outbox WHERE bot=? AND peer=? AND state='pending'",
                            (bot, peer)).fetchone()[0] >= 200:
                raise ValueError('QQ 待发队列已满，请稍后再试。')
            conn.execute("INSERT INTO outbox(id,bot,peer,content,created,kind,payload,expires) "
                         "VALUES(?,?,?,'',?,'emoji',?,?)", (key, bot, peer, stamp, payload, stamp + 120))
        return 'queued'

    def claim_group_cooldown(self, group_id: str, *, cooldown: int, bot_id: str = '', now: float | None = None) -> bool:
        if cooldown <= 0:
            return True
        stamp = time.time() if now is None else now
        with self.connect() as conn:
            result = conn.execute('''INSERT INTO group_cooldowns(group_id,last_at) VALUES(?,?)
                ON CONFLICT(group_id) DO UPDATE SET last_at=excluded.last_at
                WHERE group_cooldowns.last_at <= ?''', (f'{bot_id}:{group_id}', stamp, stamp - cooldown))
            return bool(result.rowcount)

    def pending(self, bot: str, peer: str = '') -> dict | None:
        """取一条待发消息；peer 为空时取任意发送方（发送循环用）。

        历史签名是 (bot, peer) 只发主人；好友白名单后 outbox 里有多人的
        消息，发送循环必须逐条按各自 peer 发出，否则好友的回复永远 pending。
        """
        with self.connect() as conn:
            if peer:
                row = conn.execute("SELECT * FROM outbox WHERE bot=? AND peer=? AND state='pending' ORDER BY seq LIMIT 1",
                                   (bot, peer)).fetchone()
            else:
                row = conn.execute("SELECT * FROM outbox WHERE bot=? AND state='pending' ORDER BY seq LIMIT 1",
                                   (bot,)).fetchone()
            return dict(row) if row else None

    def queued_count(self, bot: str, peer: str) -> int:
        with self.connect() as conn:
            return conn.execute("SELECT COUNT(*) FROM outbox WHERE bot=? AND peer=? AND state='pending'", (bot, peer)).fetchone()[0]

    def delivery(self, seq: int, state: str, detail: str = '', receipt: str = '') -> None:
        with self.connect() as conn:
            conn.execute("UPDATE outbox SET state=?, delivery_detail=?, receipt_id=?, "
                         "content=CASE WHEN ?='sent' THEN '' ELSE content END WHERE seq=?",
                         (state, detail[:200], str(receipt)[:64], state, seq))

    def emoji_deliveries(self, bot: str) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute("SELECT state,created,delivery_detail,receipt_id,peer FROM outbox "
                                "WHERE bot=? AND kind='emoji' ORDER BY seq DESC LIMIT 8", (bot,)).fetchall()
        return [{'state': row['state'], 'created': row['created'], 'detail': row['delivery_detail'],
                 'receiptReceived': row['state'] == 'sent',
                 'channel': 'group' if row['peer'].startswith('group:') else 'private'} for row in rows]

    def recover(self) -> None:
        with self.connect() as conn:
            # QQ provides no idempotency key for sending. Lost acknowledgements
            # must not cause repeated chat output on reconnect or restart.
            conn.execute("UPDATE outbox SET state='uncertain', delivery_detail='连接中断，发送回执未确认。' WHERE state='sending'")
            conn.execute("UPDATE inbox SET state='interrupted' WHERE state IN ('received','running')")
            conn.execute("UPDATE inbox SET state='interrupted' WHERE state='queued'")
            # Approvals never survive a restart: the run that asked is gone.
            conn.execute("UPDATE approvals SET state='expired' WHERE state='waiting'")
            cutoff = time.time() - 30 * 86400
            conn.execute("DELETE FROM inbox WHERE created < ?", (cutoff,))
            conn.execute("DELETE FROM outbox WHERE created < ?", (cutoff,))


HELP = ("直接发文字即可与桌宠继续对话。\n/状态 查看当前进度\n/结果 重发当前会话最近的回复\n"
        "/停止 取消当前执行\n/新对话 开始独立会话（旧记录保留）\n"
        "需要工具授权时，请在电脑的桌宠空间确认。\n"
        "（若电脑上把 QQ 主人权限设为“完整”，可长按那条确认消息选“回复”，再回“确认”或“拒绝”。）")

# 一条 QQ 消息最多带的图片数；与附件库的 LIMITS 对齐（那边是 8，
# QQ 场景收紧到 4：私聊连发 8 张图的场景罕见，小上限能更早拦异常消息）。
_MAX_IMAGES_PER_MESSAGE = 4

GROUP_HELP = ('@机器人 后发送文字或图片即可聊天，全群共享当前对话。\n'
              '/状态 查看进度\n/结果 查看最近回复\n/停止 取消当前执行并清空排队\n'
              '/新对话 开始新的群对话\n可按配置搜索网页、回忆本群历史；不能读取私人记忆或操作电脑。')


def _fetch_image(url: str, *, group: bool = False) -> bytes | None:
    """下载 OneBot 图片段指向的图片。失败返回 None（不阻断文字处理）并写日志。

    信任边界：URL 来自 NapCat（本机回环的接入端），不是模型输出，
    但下载结果仍要走附件库的先验后存（admit 解码+尺寸校验+重编码），
    恶意构造的图片文件在入库层被拦。
    """
    try:
        import httpx
        # 同步客户端：这里运行在 router.handle 的工作线程里，不是事件循环。
        # NapCat 的图片 URL 多为 multimedia.nt.qq.com，走系统代理是合理的。
        with httpx.Client(timeout=20.0, follow_redirects=False) as client:
            for _ in range(5):
                if group:
                    parsed = urlsplit(url)
                    host = (parsed.hostname or '').lower()
                    if (parsed.scheme not in {'http', 'https'} or parsed.username or parsed.password
                            or parsed.port not in {None, 80, 443}
                            or not any(host == domain or host.endswith('.' + domain)
                                       for domain in ('qq.com', 'qq.com.cn', 'qpic.cn', 'gtimg.cn'))):
                        # 域名/形式不符必须留日志：这里静默丢图时用户只能看到
                        # 「看不到图」，排查无从下手（实测踩过：白名单外域名
                        # 被吞，无任何 WARNING）。.com.cn 变体与主域一致对待。
                        _log.warning('QQ 群图片 URL 不在允许域名内，已丢弃：host=%s', host or '(空)')
                        return None
                with client.stream('GET', url) as response:
                    if response.is_redirect:
                        from urllib.parse import urljoin
                        url = urljoin(url, response.headers.get('location', ''))
                        continue
                    if response.status_code != 200:
                        _log.warning('QQ 图片下载失败 HTTP %s', response.status_code)
                        return None
                    data = bytearray()
                    for chunk in response.iter_bytes():
                        data.extend(chunk)
                        if len(data) > LIMITS['maxImageBytes']:
                            _log.warning('QQ 图片超过下载大小限制')
                            return None
                    return bytes(data) or None
        return None
    except Exception as exc:
        _log.warning('QQ 图片下载异常: %s', type(exc).__name__)
        return None

# 忙碌提示：本地随机挑一条，不花模型调用（忙的时候更不该加延迟）。
# 语气与 anon 的角色卡一致：松弛、轻微俏皮、不客服腔。
_BUSY_REPLIES = (
    "还在忙上一条呢，稍等一下下 ovo",
    "上一条还在处理中，等它弄完再发新的嘛 (｡•́︿•̀｡)",
    "慢一点慢一点，手头这条还没搞完呢 o.o",
    "等一下下~ 正在处理你上一句话 (๑•̀ㅂ•́)و",
    "还在想上一条呢，马上就好啦 ovo",
    "别急嘛，上一条还在跑 (´･ω･`)",
    "喘口气~ 上一条还没处理完 (ovo)",
    "排队排队，上一条还没弄完呢 ╰(°▽°)╯",
)


# Decision 0012: answers to an approval message, matched exactly after trimming
# punctuation. Anything else in reply to it is not an answer.
_APPROVE_WORDS = frozenset({'确认', '同意', '允许', '可以', '好', 'y', 'yes', 'ok'})
_REJECT_WORDS = frozenset({'拒绝', '不同意', '不允许', '不行', '不', 'n', 'no', '取消'})
APPROVAL_TTL_SECONDS = 60.0


def approval_answer(text: str) -> str:
    """'approve', 'reject', or '' for anything that is not a plain answer."""
    word = re.sub(r"[\s。！!，,.~～]+", "", str(text or "")).lower()
    if word in _APPROVE_WORDS:
        return 'approve'
    if word in _REJECT_WORDS:
        return 'reject'
    return ''


def _busy_reply() -> str:
    """随机忙碌提示；末尾附上可用的命令提示，不想看的用户可以忽略。"""
    from random import choice
    return choice(_BUSY_REPLIES) + "\n（急的话发 /停止 可以取消上一条）"


class QQRouter:
    def __init__(self, settings: QQSettings, store: QQStore, *, bridge, wake=lambda: None):
        self.settings, self.store = settings, store
        # 每个发送方各自的命名空间：好友与主人、好友与好友之间
        # 会话绑定、记忆、工作区全部隔离。bridge 按消息对延迟创建。
        self._bridges: dict[str, ConversationBridge] = {}
        # 由组装方（QQChannelService）提供 factory(peer_id) -> ConversationBridge，
        # 带上共享 Host。单个 bridge 实例为所有人共用，只供测试。
        self._bridge_factory = bridge if callable(bridge) else (lambda peer: bridge)
        self.wake = wake
        self._lock = threading.RLock()
        self._closed = False
        self._peer_locks: dict[str, threading.RLock] = {}
        self._group_queue: dict[str, deque[tuple[PrivateMessage, float]]] = defaultdict(deque)
        self._group_timers: dict[str, threading.Timer] = {}
        self._group_queue_limit = 8
        self._group_queue_ttl = 120.0
        # 群里未 @ 消息携带的图片缓存：发图再打字 @ 是最自然的用户行为，
        # 但未 @ 的消息整条静默丢弃，图就永远丢了。这里按群缓存最近的图片
        # URL（带时间戳），下一条被 @ 的消息自动带上——机器人像能看到
        # 群里的图。只存 URL 不下载：没被用到就不花流量。
        self._group_image_cache: dict[str, deque[tuple[tuple[str, ...], float]]] = defaultdict(deque)
        self._group_image_cache_limit = 4  # 每群最多缓存 4 条带图消息
        self._group_image_cache_ttl = 300.0  # 5 分钟内有效
        # Decision 0012: one timer per approval message; on expiry the item is
        # answered "reject" in the host, not only ignored on the QQ side.
        self.approval_ttl = APPROVAL_TTL_SECONDS
        self._approval_timers: dict[str, threading.Timer] = {}

    def _peer_lock(self, peer: str):
        with self._lock:
            return self._peer_locks.setdefault(peer, threading.RLock())

    def _namespace(self, peer: str) -> str:
        if peer.startswith('group:'):
            return f"qq:group:{self.settings.bot_id}:{peer.split(':', 1)[1]}"
        return f"qq:{self.settings.bot_id}:{peer}"

    def _bridge(self, peer_id: str) -> ConversationBridge:
        bridge = self._bridges.get(peer_id)
        if bridge is None:
            bridge = self._bridge_factory(peer_id)
            self._bridges[peer_id] = bridge
        return bridge

    @property
    def bridge(self) -> ConversationBridge:
        """向后兼容：主人命名空间的桥。"""
        return self._bridge(self.settings.owner_id)

    def reply(self, message: PrivateMessage, key: str, text: str) -> None:
        # Markdown/LaTeX → QQ 纯文本：提示词引导是软约束，出口转换是硬保证。
        # 群里不用引用回复：引用会让每条消息都顶一段被引原文，群成员看着
        # 像在「逐字批改」；直接发文本更像群友发言。
        self.store.enqueue(message.bot_id, message.peer_id, message.key + ':' + key, to_qq_text(text))
        self.wake()

    def handle(self, message: PrivateMessage, *, _claimed=False) -> None:
        with self._peer_lock(message.peer_id):
            if self._closed or message.bot_id != self.settings.bot_id:
                return
            if message.is_group:
                if (message.group_id not in self.settings.group_ids
                        or message.peer_id != f'group:{message.group_id}'
                        or not qq_id(message.sender_id) or message.sender_id == self.settings.bot_id):
                    return
            elif message.peer_id not in self.settings.allowed_peers:
                return
            if not _claimed and not self.store.claim(message):
                return
            if not _claimed and message.is_group and message.text != '/停止' and not self.store.claim_group_cooldown(
                    message.group_id, cooldown=self.settings.group_cooldown_seconds, bot_id=message.bot_id):
                # 冷却不再完全静默：被丢弃的消息留一行日志可查，图片仍进缓存
                _log.info('群 %s 消息 %s 冷却期内被忽略', message.group_id, message.message_id)
                self.store.record(message.key, 'cooldown')
                self.cache_group_images(message)
                return
            if self._answer_approval(message):
                return
            if message.image_error:
                self.reply(message, 'notice', message.image_error)
                self.store.record(message.key, 'failed')
                return
            if message.unsupported or (not message.text and not message.image_urls) or len(message.text) > 8000:
                self.reply(message, 'notice', '这边目前只看得懂文字和图片哦，语音文件先转成文字再发给我吧 (｡•́︿•̀｡)')
                self.store.record(message.key, 'done')
                return
            # QQ 图片 → 附件库：下载后走 admit（解码/尺寸/重编码校验），
            # 入库失败只丢弃该图不阻断文字。
            sid = self.store.binding(message.bot_id, message.peer_id)
            try:
                bridge = self._bridge(message.peer_id)
                try:
                    session = bridge.get_session(sid) if sid else None
                except SessionScopeMismatch:
                    # A stale binding is only an address. Never weaken validation or
                    # continue another user's session to recover a broken mapping.
                    _log.warning('QQ 会话绑定范围不匹配，已解除旧绑定；本次消息使用当前渠道范围')
                    session = None
                if sid and session is None:
                    self.store.bind(message, '')
                    sid = ''
                if message.text.startswith('/'):
                    if not message.image_urls:
                        self._command(message, sid, session)
                        self.store.record(message.key, 'done', sid)
                        return
                busy = bool(sid and bridge.is_busy(sid))
                if busy or (message.is_group and not _claimed and self._group_queue.get(message.peer_id)):
                    if message.is_group:
                        pending = self._group_queue[message.peer_id]
                        if len(pending) >= self._group_queue_limit:
                            self.store.record(message.key, 'queue_full', sid)
                            return
                        pending.append((message, time.monotonic() + self._group_queue_ttl))
                        self.store.record(message.key, 'queued', sid)
                        self._schedule_group_drain(message.peer_id)
                        return
                    self.reply(message, 'busy', _busy_reply())
                    self.store.record(message.key, 'done', sid)
                    return
                # Explicit pictures/replies take precedence over cached group
                # images, so an unrelated recent picture is not mixed in.
                urls = message.image_urls
                if message.is_group and not urls and not message.reply_id:
                    urls = self._take_cached_group_images(message.peer_id)
                attachments = self._admit_urls(message, urls)
                if urls:
                    _log.info('QQ 图片处理：请求 %d 张，成功 %d 张', len(urls), len(attachments))
                    if not attachments:
                        self.reply(message, 'notice', '这次图片没能下载或读取，请将图片和问题一起重新发送。')
                        self.store.record(message.key, 'failed', sid)
                        return
                    if len(attachments) < len(urls):
                        message = replace(message, text=message.text +
                            f'\n[附件状态：{len(urls)} 张图片中仅 {len(attachments)} 张读取成功，'
                            '请明确告知缺图，只分析实际收到的图片。]')
                if not message.text and not attachments:
                    self.store.record(message.key, 'failed', sid)
                    return
                self._submit(message, sid, bridge, attachments)
            except Exception as exc:
                # Keep useful call sites, never exception text/source lines/locals:
                # provider exceptions may contain URLs, credentials or chat text.
                frames = ' -> '.join(
                    f'{Path(frame.f_code.co_filename).name}:{line} ({frame.f_code.co_name})'
                    for frame, line in walk_tb(exc.__traceback__))
                _log.error('QQ 消息处理失败 [%s]: %s', type(exc).__name__, frames)
                self.store.record(message.key, 'failed', sid)
                self.reply(message, 'failure', '这次处理失败了，请稍后再发。' if message.is_group else
                           '这边出问题了，请去电脑上检查模型配置和运行记录。不会自动重试。')
                if message.is_group:
                    self._schedule_group_drain(message.peer_id)

    def _submit(self, message: PrivateMessage, sid: str, bridge: ConversationBridge, attachments: list) -> None:
        state = {'answered': False, 'finished': False, 'search_announced': False}
        callback_lock = threading.RLock()

        def on_message(text):
            with callback_lock:
                self.reply(message, 'final', text)
                state['answered'] = True

        def on_finished(status):
            with callback_lock:
                state['finished'] = True
                if not state['answered']:
                    self.reply(message, 'final', '这轮被取消啦。' if status == 'cancelled' else
                        '这次没拿到完整回复，请稍后再发。' if message.is_group else
                        '这次没拿到完整回复，去电脑上的桌宠空间看看运行记录吧；不会自动重跑的。')
            if message.is_group:
                self._schedule_group_drain(message.peer_id)

        def on_interaction(interaction):
            if message.is_group:
                if (interaction.get('type') == 'tool_call' and interaction.get('name') == 'web_search'
                        and interaction.get('status') == 'running'):
                    with callback_lock:
                        if (not self._closed and not state['answered'] and not state['finished']
                                and not state['search_announced']):
                            self.reply(message, 'search-progress', '正在查资料，整理好就回复你。')
                            state['search_announced'] = True
                return
            if interaction.get('status') == 'waiting' and interaction.get('type') == 'confirmation':
                self._ask_approval(message, interaction)

        events = ConversationEvents(on_message=on_message, on_finished=on_finished,
                                    on_interaction=on_interaction)
        submit_id = 'qq:' + message.key
        sender = (f'group:{message.group_id}:{message.sender_id}' if message.is_group
                  else '' if message.peer_id == self.settings.owner_id else message.peer_id)
        content = message.text
        if message.is_group:
            profile = (message.sender_info.context() + '\n' if message.sender_info
                       and message.sender_info.user_id == message.sender_id else '')
            content = f'[群成员 QQ {message.sender_id}]\n{profile}{message.text}'
        result = bridge.submit(content, session_id=sid,
            client_submit_id=submit_id, events=events, sender_id=sender,
            attachments=[ref.to_json() for ref in attachments] or None)
        if not sid:
            sid = result['sessionId']
            self.store.bind(message, sid)
        self.store.record(message.key, 'submitted', sid, result['turnId'])

    # —— Decision 0012: confirmations answered in the owner's private chat ——

    def _owner_full(self, message: PrivateMessage, session_id: str) -> bool:
        """The owner's private chat in the full tier, by host records."""
        if message.is_group or message.peer_id != self.settings.owner_id:
            return False
        import importlib
        access = importlib.import_module('personai.channels.qq_owner_access')
        return bool(session_id) and access.full_owner_session(session_id)

    def _ask_approval(self, message: PrivateMessage, interaction: dict) -> None:
        """Send the approval message. Outside the owner's full tier, point to
        the computer as before; inside it, send what will be done and bind the
        message to this one item, answered by quoting it."""
        interaction_id = str(interaction.get('interactionId') or '')
        # A new conversation is bound only after submit returns; the host fills
        # the payload's session id, and the host's own records are checked next.
        session_id = (str(interaction.get('sessionId') or '')
                      or self.store.binding(message.bot_id, message.peer_id))
        key = 'approval:' + interaction_id
        pending = None
        if interaction_id and self._owner_full(message, session_id):
            # The item as the host recorded it, not as the callback describes it.
            try:
                items = self._bridge(message.peer_id).pending(session_id)
            except (ValueError, SessionScopeMismatch):
                items = []  # not this peer's session
            pending = next((item for item in items if item.get('interactionId') == interaction_id
                            and item.get('status') == 'waiting'), None)
        if pending is None:
            self.reply(message, key, '这一步需要你确认，请打开电脑上的桌宠空间查看具体操作并允许或拒绝。也可发 /停止 取消。')
            return
        question = self._bridge(message.peer_id).confirmation_question(interaction)
        ttl = self.approval_ttl
        text = (f'{question}\n\n请长按这条消息选“回复”，回“确认”执行或“拒绝”取消；'
                f'{int(ttl)} 秒内不回按拒绝处理。直接发“确认”不算数。也可在电脑上处理。')
        # Command text is sent as is: QQ markdown conversion would change it.
        self.store.enqueue(message.bot_id, message.peer_id, message.key + ':' + key, text)
        outbox_id = f'{message.key}:{key}:0'
        self.store.record_approval(outbox_id, bot=message.bot_id, peer=message.peer_id,
                                   session=session_id, turn=str(pending.get('turnId') or ''),
                                   interaction=interaction_id, ttl=ttl)
        timer = threading.Timer(ttl, self._expire_approval, args=(message, outbox_id, session_id, interaction_id))
        timer.daemon = True
        with self._lock:
            if not self._closed:
                self._approval_timers[outbox_id] = timer
                timer.start()
        self.wake()

    def _drop_approval_timer(self, outbox_id: str) -> None:
        with self._lock:
            timer = self._approval_timers.pop(outbox_id, None)
        if timer:
            timer.cancel()

    def _expire_approval(self, message: PrivateMessage, outbox_id: str, session_id: str,
                         interaction_id: str, *, notify: bool = True) -> None:
        """No answer in time: the item is rejected in the host, once. Marking
        it expired only on the QQ side would leave the run waiting forever."""
        self._drop_approval_timer(outbox_id)
        if self._closed or not self.store.settle_approval(outbox_id, 'expired'):
            return  # answered, revoked, or already handled
        try:
            result = self._bridge(message.peer_id).respond_interaction(
                session_id, interaction_id, 'reject', content='QQ 确认超时，按拒绝处理',
                client_submit_id='qq-timeout:' + outbox_id)
        except PermissionError:
            # The tier dropped without going through the settings save (the
            # file was edited directly): end the run, as revocation would.
            self._cancel_quietly(message, session_id)
            return
        except (ValueError, SessionScopeMismatch):
            return  # the session is gone
        if result.get('ok') and notify:
            self.reply(message, 'approval-timeout:' + interaction_id,
                       f'刚才那条确认 {int(self.approval_ttl)} 秒内没有回答，已按拒绝处理，没有执行。')

    def _cancel_quietly(self, message: PrivateMessage, session_id: str) -> None:
        try:
            self._bridge(message.peer_id).cancel(session_id)
        except (ValueError, SessionScopeMismatch):
            pass

    def _answer_approval(self, message: PrivateMessage) -> bool:
        """Handle an owner's answer to an approval message. Returns True when the
        message was an answer (handled here, never passed to the model)."""
        if message.is_group or message.peer_id != self.settings.owner_id:
            return False
        answer = approval_answer(message.text)
        if not answer or message.image_urls:
            return False
        if not message.reply_id:
            pending = self.store.binding(message.bot_id, message.peer_id)
            if pending and self._owner_full(message, pending) and self._has_waiting_approval(message):
                self.reply(message, 'approval-howto', '请长按那条确认消息选“回复”再回“确认”或“拒绝”；直接发的“确认”不会批准任何操作。')
                self.store.record(message.key, 'done', pending)
                return True
            return False
        approval = self.store.approval_for_receipt(message.bot_id, message.peer_id, message.reply_id)
        if approval is None:
            return False  # quoting something else: an ordinary message
        session_id = approval['session']
        text = self._settle_answer(message, approval, answer)
        self.reply(message, 'approval-result', text)
        self.store.record(message.key, 'done', session_id)
        return True

    def _has_waiting_approval(self, message: PrivateMessage) -> bool:
        with self.store.connect() as conn:
            return conn.execute("SELECT 1 FROM approvals WHERE bot=? AND peer=? AND state='waiting' AND expires>?",
                                (message.bot_id, message.peer_id, time.time())).fetchone() is not None

    def _settle_answer(self, message: PrivateMessage, approval: dict, answer: str) -> str:
        """Check the answer against the item it quotes, then answer it once."""
        outbox_id, session_id = approval['outbox_id'], approval['session']
        if approval['state'] != 'waiting':
            return '这条确认已经处理过或已失效，没有执行任何操作。'
        if approval['expires'] <= time.time():
            # The record's deadline holds even when the timer is late.
            self._expire_approval(message, outbox_id, session_id, approval['interaction'], notify=False)
            return '这条确认已超时，按拒绝处理，没有执行。'
        if not self._owner_full(message, session_id):
            # Tier dropped without the settings save: void the item and end
            # the run, as revocation does.
            if self.store.settle_approval(outbox_id, 'revoked'):
                self._drop_approval_timer(outbox_id)
                self._cancel_quietly(message, session_id)
            return '主人 QQ 现在不是完整权限档，这条确认已失效，没有执行。'
        if session_id != self.store.binding(message.bot_id, message.peer_id):
            self.store.settle_approval(outbox_id, 'revoked')
            return '这条确认属于之前的会话，已失效，没有执行。'
        if not self.store.settle_approval(outbox_id, 'answering'):
            return '这条确认已经处理过，没有重复执行。'
        self._drop_approval_timer(outbox_id)
        bridge = self._bridge(message.peer_id)
        try:
            result = bridge.respond_interaction(session_id, approval['interaction'], answer,
                content='主人在 QQ 回复：' + ('确认' if answer == 'approve' else '拒绝'),
                client_submit_id='qq:' + message.key)
        except (PermissionError, ValueError):
            self.store.settle_approval(outbox_id, 'failed', only_if='answering')
            return '这条确认没能提交，没有执行；请在电脑上的桌宠空间处理。'
        self.store.settle_approval(outbox_id, 'answered' if result.get('ok') else 'stale', only_if='answering')
        if not result.get('ok'):
            return '这条确认已经在电脑上处理过或已失效，没有重复执行。'
        return '好，这就去做。' if answer == 'approve' else '好，不做这一步。'

    def _schedule_group_drain(self, peer: str) -> None:
        with self._peer_lock(peer):
            if self._closed or not self._group_queue.get(peer) or peer in self._group_timers:
                return
            timer = threading.Timer(.5, self._drain_group, args=(peer,))
            timer.daemon = True
            self._group_timers[peer] = timer
            timer.start()

    def cache_group_images(self, message: PrivateMessage) -> None:
        """缓存未 @ 群消息里的图片，供下一条被 @ 的消息附带。"""
        if not message.is_group or not message.image_urls:
            return
        with self._peer_lock(message.peer_id):
            cache = self._group_image_cache[message.peer_id]
            now = time.monotonic()
            while cache and cache[0][1] <= now - self._group_image_cache_ttl:
                cache.popleft()
            if len(cache) >= self._group_image_cache_limit:
                cache.popleft()
            cache.append((message.image_urls, now))
            _log.info('群 %s 缓存图片消息 %s（%d 张，未 @）',
                      message.group_id, message.message_id, len(message.image_urls))

    def _take_cached_group_images(self, peer: str) -> tuple[str, ...]:
        """取走并清空该群缓存的图片 URL（时间窗口外的不给）。"""
        with self._peer_lock(peer):
            cache = self._group_image_cache.get(peer)
            if not cache:
                return ()
            now = time.monotonic()
            urls: list[str] = []
            while cache:
                batch, stamp = cache.popleft()
                if stamp > now - self._group_image_cache_ttl:
                    urls.extend(batch)
            if not urls:
                self._group_image_cache.pop(peer, None)
            return tuple(urls[:_MAX_IMAGES_PER_MESSAGE])

    def _drain_group(self, peer: str) -> None:
        with self._peer_lock(peer):
            self._group_timers.pop(peer, None)
            if self._closed:
                return
            pending = self._group_queue.get(peer)
            while pending and pending[0][1] <= time.monotonic():
                expired, _ = pending.popleft()
                self.store.record(expired.key, 'expired')
            if not pending:
                self._group_queue.pop(peer, None)
                return
            try:
                bridge = self._bridge(peer)
                sid = self.store.binding(self.settings.bot_id, peer)
                if sid and bridge.is_busy(sid):
                    return
                message, _deadline = pending.popleft()
                if not pending:
                    self._group_queue.pop(peer, None)
                self.handle(message, _claimed=True)
            except Exception:
                _log.warning('群消息队列处理失败', exc_info=True)
            finally:
                self._schedule_group_drain(peer)

    def _admit_urls(self, message: PrivateMessage, urls: tuple[str, ...]) -> list:
        """下载指定 URL 的 QQ 图片并入库（消息自带图和缓存图共用）。"""
        refs = []
        for url in urls:
            data = _fetch_image(url, group=True) if message.is_group else _fetch_image(url)
            if data is None:
                continue
            try:
                from personai.attachments.store import admit
                refs.append(admit(data, name='qq-image'))
            except Exception as exc:
                from personai.attachments.store import AttachmentError
                if isinstance(exc, AttachmentError):
                    _log.warning('QQ 图片入库被拒：%s', exc.code)
                else:
                    _log.warning(f"QQ 图片入库异常: {type(exc).__name__}: {exc}")
                continue  # 入库校验失败（非图/超大/损坏）只丢这张
        return refs

    def _command(self, message: PrivateMessage, sid: str, session: dict | None) -> None:
        command = message.text
        bridge = self._bridge(message.peer_id)
        if command == '/帮助':
            text = GROUP_HELP if message.is_group else HELP
        elif command == '/新对话':
            if (sid and bridge.is_busy(sid)) or (message.is_group and self._group_queue.get(message.peer_id)):
                text = '上一条还在处理中，等它完成或先发 /停止，再并新对话哦 (´･ω･`)'
            else:
                self.store.bind(message, '')
                text = ('已切换到新的群对话，之前的群历史仍可按配置回忆。' if message.is_group else
                        '已切换到新对话，下一条文字会创建独立会话；旧记录仍在桌宠空间。')
        elif command == '/停止':
            if message.is_group:
                for queued, _deadline in self._group_queue.pop(message.peer_id, ()):
                    self.store.record(queued.key, 'cancelled')
            result = bridge.cancel(sid) if sid else {}
            text = '好嘞，停下来啦。已经做过的部分不会撤回哦。' if result.get('ok') else '现在没有在跑的东西，不用停 (・ω・)？'
        elif command == '/状态':
            waiting = bridge.pending(sid) if sid else []
            labels = {'running': '处理中', 'completed': '已完成', 'failed': '失败',
                      'cancelled': '已取消', 'interrupted': '已中断', 'paused': '已暂停', 'pausing': '准备暂停'}
            text = ('当前会话：' + ('等待你在桌宠空间确认操作' if waiting else
                    labels.get(str(session.get('status')), '尚未开始'))) if session else '还没有开始过对话，直接发文字就行哦 ovo'
        elif command == '/结果':
            text = (bridge.latest_reply(sid) if sid else '') or '这边还没有发过完整回复呢，先聊点什么吧 ovo'
        else:
            text = GROUP_HELP if message.is_group else HELP
        self.reply(message, 'command', text)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            peers = list(self._peer_locks)
            approval_timers = list(self._approval_timers.values())
            self._approval_timers.clear()
        for timer in approval_timers:
            timer.cancel()
        for peer in peers:
            with self._peer_lock(peer):
                timer = self._group_timers.pop(peer, None)
                if timer:
                    timer.cancel()
                for message, _deadline in self._group_queue.pop(peer, ()):
                    self.store.record(message.key, 'interrupted')
            # Disabling transport doesn't silently cancel existing desktop work.
            # Existing work/approval remains visible and controllable in the room.
