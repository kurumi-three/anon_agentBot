"""Private OneBot message routing into the existing desktop assistant.

No Qt, network calls or model implementation. The channel database stores only
bindings, deduplication receipts and delivery state; AgentHost owns chat history.
"""
from __future__ import annotations

import hashlib
import ipaddress
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from personai.channels.conversation_bridge import ConversationBridge, ConversationEvents
from personai.channels.qq_text import to_qq_text
from personai.attachments.store import LIMITS
from personai.common.log import get_logger
from personai.config import atomic_write_json, get_personai_dir, load_json_guarded
from personai.common.secret_store import SecretStoreError, protect_secret, unprotect_secret


from personai.common.log import get_logger

_log = get_logger("qq_channel")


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
                      _parse_name_list(raw.get("friendTools")))


def save_qq_settings(settings: QQSettings, *, new_token: str = "") -> None:
    path = get_personai_dir() / "qq-channel.json"
    raw = load_json_guarded(path, {})
    raw = raw if isinstance(raw, dict) else {}
    # Blank password field retains the existing credential. Never render it in UI.
    token = new_token or (load_qq_settings().token if settings.enabled else "")
    effective = QQSettings(settings.enabled, settings.url.strip(), settings.bot_id.strip(),
                           settings.owner_id.strip(), token, _parse_friend_ids(settings.friend_ids),
                           _parse_name_list(settings.friend_tools))
    if settings.enabled:
        effective.validate()
    protected = str(raw.get("tokenProtected") or "")
    if new_token:
        if os.name != "nt":
            raise SecretStoreError("此平台请用 PERSONAI_QQ_ACCESS_TOKEN 环境变量提供口令，输入框留空。")
        protected = protect_secret(new_token)
    atomic_write_json(path, {"schemaVersion": 1, "enabled": settings.enabled,
        "url": effective.url, "botId": effective.bot_id, "ownerId": effective.owner_id,
        "friendIds": list(effective.friend_ids),
        "friendTools": list(effective.friend_tools),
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

    @property
    def key(self) -> str:
        return hashlib.sha256(f"{self.bot_id}:{self.peer_id}:{self.message_id}".encode()).hexdigest()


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
                          tuple(image_urls[:_MAX_IMAGES_PER_MESSAGE]))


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
                    state TEXT NOT NULL DEFAULT 'pending', created REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS qq_outbox_pending ON outbox(bot,peer,state,seq);
            """)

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

    def enqueue(self, bot: str, peer: str, key: str, text: str) -> None:
        # Bound an individual reply. Full output remains in the canonical history.
        if len(text) > 28000:
            text = text[:28000] + "\n（内容较长，完整结果请在桌宠空间查看。）"
        # QQ 渠道用纯文本模式，无需分段切分
        parts = [text]
        with self.connect() as conn:
            for index, part in enumerate(parts):
                prefix = f"[{index + 1}/{len(parts)}] " if len(parts) > 1 else ""
                conn.execute("INSERT OR IGNORE INTO outbox(id,bot,peer,content,created) VALUES(?,?,?,?,?)",
                    (f"{key}:{index}", bot, peer, prefix + part, time.time()))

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

    def delivery(self, seq: int, state: str) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE outbox SET state=?, content=CASE WHEN ?='sent' THEN '' ELSE content END WHERE seq=?",
                         (state, state, seq))

    def recover(self) -> None:
        with self.connect() as conn:
            # QQ provides no idempotency key for sending. Lost acknowledgements
            # must not cause repeated chat output on reconnect or restart.
            conn.execute("UPDATE outbox SET state='uncertain' WHERE state='sending'")
            conn.execute("UPDATE inbox SET state='interrupted' WHERE state IN ('received','running')")
            cutoff = time.time() - 30 * 86400
            conn.execute("DELETE FROM inbox WHERE created < ?", (cutoff,))
            conn.execute("DELETE FROM outbox WHERE created < ?", (cutoff,))


HELP = ("直接发文字即可与桌宠继续对话。\n/状态 查看当前进度\n/结果 重发当前会话最近的回复\n"
        "/停止 取消当前执行\n/新对话 开始独立会话（旧记录保留）\n"
        "需要工具授权时，请在电脑的桌宠空间确认；QQ 暂不接受授权指令。")

# 一条 QQ 消息最多带的图片数；与附件库的 LIMITS 对齐（那边是 8，
# QQ 场景收紧到 4：私聊连发 8 张图的场景罕见，小上限能更早拦异常消息）。
_MAX_IMAGES_PER_MESSAGE = 4


def _fetch_image(url: str) -> bytes | None:
    """下载 OneBot 图片段指向的图片。失败返回 None（不阻断文字处理）并写日志。

    信任边界：URL 来自 NapCat（本机回环的接入端），不是模型输出，
    但下载结果仍要走附件库的先验后存（admit 解码+尺寸校验+重编码），
    恶意构造的图片文件在入库层被拦。
    """
    try:
        import httpx
        # 同步客户端：这里运行在 router.handle 的工作线程里，不是事件循环。
        # NapCat 的图片 URL 多为 multimedia.nt.qq.com，走系统代理是合理的。
        with httpx.Client(timeout=20.0, follow_redirects=True) as client:
            response = client.get(url)
        if response.status_code != 200:
            _log.warning(f"QQ 图片下载失败 HTTP {response.status_code}: {url[:80]}")
            return None
        data = response.content
        if not data or len(data) > LIMITS["maxImageBytes"]:
            _log.warning(f"QQ 图片内容异常（{len(data or b'')} bytes）")
            return None
        return data
    except Exception as exc:
        _log.warning(f"QQ 图片下载异常: {type(exc).__name__}: {exc}")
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


def _busy_reply() -> str:
    """随机忙碌提示；末尾附上可用的命令提示，不想看的用户可以忽略。"""
    from random import choice
    return choice(_BUSY_REPLIES) + "\n（急的话发 /停止 可以取消上一条）"


class QQRouter:
    def __init__(self, settings: QQSettings, store: QQStore, *, bridge=None, wake=lambda: None):
        self.settings, self.store = settings, store
        # 每个发送方各自的命名空间：好友与主人、好友与好友之间
        # 会话绑定、记忆、工作区全部隔离。bridge 按消息对延迟创建。
        self._bridges: dict[str, ConversationBridge] = {}
        # 向后兼容：旧调用方传单个 bridge 实例——所有人共用（测试/旧代码路径）。
        # 新代码应传 factory(peer_id) -> ConversationBridge。
        if bridge is not None and not callable(bridge):
            self._bridge_factory = lambda peer: bridge
        else:
            self._bridge_factory = bridge or (lambda peer: ConversationBridge(channel='qq',
                workspace_id=f'qq:{settings.bot_id}:{peer}'))
        self.wake = wake
        self._lock = threading.RLock()
        self._closed = False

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
        self.store.enqueue(message.bot_id, message.peer_id, message.key + ':' + key, to_qq_text(text))
        self.wake()

    def handle(self, message: PrivateMessage) -> None:
        with self._lock:
            if self._closed or message.bot_id != self.settings.bot_id or message.peer_id not in self.settings.allowed_peers:
                return
            if not self.store.claim(message):
                return
            if message.unsupported or (not message.text and not message.image_urls) or len(message.text) > 8000:
                self.reply(message, 'notice', '这边目前只看得懂文字和图片哦，语音文件先转成文字再发给我吧 (｡•́︿•̀｡)')
                self.store.record(message.key, 'done')
                return
            # QQ 图片 → 附件库：下载后走 admit（解码/尺寸/重编码校验），
            # 入库失败只丢弃该图不阻断文字。
            attachments = self._admit_images(message)
            sid = self.store.binding(message.bot_id, message.peer_id)
            bridge = self._bridge(message.peer_id)
            try:
                session = bridge.get_session(sid) if sid else None
                if not session:
                    sid = ''
                if message.text.startswith('/'):
                    if not attachments:  # 带图的消息不可能是纯命令
                        self._command(message, sid, session)
                        self.store.record(message.key, 'done', sid)
                        return
                if sid and bridge.is_busy(sid):
                    self.reply(message, 'busy', _busy_reply())
                    self.store.record(message.key, 'done', sid)
                    return
                # Final messages are durable before on_message.
                # Callbacks may fire before submit returns; use message identity.
                state = {'answered': False}
                callback_lock = threading.RLock()
                def on_message(text):
                    with callback_lock:
                        self.reply(message, 'final', text)
                        state['answered'] = True
                def on_finished(status):
                    with callback_lock:
                        if not state['answered']:
                            self.reply(message, 'final', '这轮被取消啦。' if status == 'cancelled' else
                                '这次没拿到完整回复，去电脑上的桌宠空间看看运行记录吧；不会自动重跑的。')
                def on_interaction(interaction):
                    if interaction.get('status') == 'waiting' and interaction.get('type') == 'confirmation':
                        self.reply(message, 'approval:' + str(interaction.get('interactionId') or ''),
                            '这一步需要你确认，请打开电脑上的桌宠空间查看具体操作并允许或拒绝。也可发 /停止 取消。')
                events = ConversationEvents(on_message=on_message, on_finished=on_finished, on_interaction=on_interaction)
                submit_id = 'qq:' + message.key
                sender = '' if message.peer_id == self.settings.owner_id else message.peer_id
                result = bridge.submit(message.text, session_id=sid,
                    client_submit_id=submit_id, events=events, sender_id=sender,
                    attachments=[ref.to_json() for ref in attachments] or None)
                if not sid:
                    sid = result['sessionId']
                    self.store.bind(message, sid)
                self.store.record(message.key, 'submitted', sid, result['turnId'])
            except Exception:
                # Don't expose provider errors/URLs/credentials to a chat gateway.
                self.store.record(message.key, 'failed', sid)
                self.reply(message, 'failure', '叝，这边出问题了，主人去电脑上看下模型配置和运行记录吧。不会自动重试的 (｡•́︿•̀｡)')

    def _admit_images(self, message: PrivateMessage) -> list:
        """下载消息里的 QQ 图片并入库。全部失败/无图返回空列表。"""
        refs = []
        for url in message.image_urls:
            data = _fetch_image(url)
            if data is None:
                continue
            try:
                from personai.attachments.store import admit
                refs.append(admit(data, name='qq-image'))
            except Exception as exc:
                from personai.attachments.store import AttachmentError
                if isinstance(exc, AttachmentError):
                    _log.warning(f"QQ 图片入库被拒（{exc.code}）：{exc.message}")
                else:
                    _log.warning(f"QQ 图片入库异常: {type(exc).__name__}: {exc}")
                continue  # 入库校验失败（非图/超大/损坏）只丢这张
        if message.image_urls and not refs and not message.text:
            # 纯图消息但一张都没进：告知而非静默吞掉
            self.reply(message, 'notice', '这张图我没能接住，去电脑日志里看下原因吧 (・ω・)？')
        return refs

    def _command(self, message: PrivateMessage, sid: str, session: dict | None) -> None:
        command = message.text
        bridge = self._bridge(message.peer_id)
        if command == '/帮助':
            text = HELP
        elif command == '/新对话':
            if sid and bridge.is_busy(sid):
                text = '上一条还在处理中，等它完成或先发 /停止，再并新对话哦 (´･ω･`)'
            else:
                self.store.bind(message, '')
                text = '已切换到新对话，下一条文字会创建独立会话；旧记录仍在桌宠空间。'
        elif command == '/停止':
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
            text = HELP
        self.reply(message, 'command', text)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            # Disabling transport doesn't silently cancel existing desktop work.
            # Existing work/approval remains visible and controllable in the room.
