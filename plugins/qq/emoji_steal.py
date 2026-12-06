"""Automatic sticker/meme collection from approved QQ chats into the managed emoji library.

Only steals explicit sticker/animated-meme segments (OneBot ``mface`` or ``image``
with ``subType == 1`` / animated-emoji summary / ``.gif``). Regular photos and
screenshots (``subType == 0``) are never stolen.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import re
import threading
import time
from urllib.parse import urlsplit, urlunsplit

from personai.common.log import get_logger
from . import emoji as qq_emoji
from .channel import QQSettings, qq_id

_log = get_logger("qq_emoji_steal")

STEAL_COOLDOWN_SECONDS = 10.0
MAX_DAILY_STEALS = 20
MAX_STEAL_BYTES = 4 * 1024 * 1024
_APPROVED_DOMAINS = ("qq.com", "qq.com.cn", "qpic.cn", "gtimg.cn", "qlogo.cn")
_SUMMARY_CLEAN_RE = re.compile(r"[\[\]【】\r\n\t]+")
_FALLBACK_EMOTION_HINTS = (
    ("happy", ("开心", "哈哈", "乐", "大笑", "笑死", "好耶", "恭喜", "庆祝", "偷笑", "得意")),
    ("agree", ("赞", "点赞", "收到", "好的", "可以", "没问题", "同意", "ok", "确实", "对")),
    ("surprised", ("惊", "震惊", "惊讶", "吃惊", "吓", "离谱", "哇", "啊")),
    ("sad", ("哭", "难过", "委屈", "伤心", "泪", "心碎", "emo", "裂开", "破防")),
    ("confused", ("问号", "疑惑", "困惑", "无语", "呆", "不懂", "啥", "汗", "尴尬")),
    ("comfort", ("抱抱", "摸头", "安慰", "加油", "辛苦", "拍拍", "贴贴", "乖")),
    ("thanks", ("谢", "感谢", "比心", "爱你", "么么")),
)


def _fallback_labels(summary: str) -> dict:
    clean = _SUMMARY_CLEAN_RE.sub("", str(summary or "")).strip()[:30]
    lower = clean.casefold()
    emotions: list[str] = []
    for key, keywords in _FALLBACK_EMOTION_HINTS:
        if any(kw in lower for kw in keywords):
            emotions.append(key)
        if len(emotions) >= 2:
            break
    if not emotions:
        emotions = ["neutral"]
    tags: list[str] = []
    if clean and clean not in ("动画表情", "魔法表情", "群聊梗图", "表情"):
        tags.append(clean[:20])
    tags.append("群聊表情")
    desc = (
        f"群聊收录表情「{clean}」，适合日常互动回应时使用"
        if clean and clean not in ("动画表情", "魔法表情", "群聊梗图", "表情")
        else "群聊收录的搞笑表情包，适合日常轻松聊天时使用"
    )
    return {"emotions": emotions, "tags": list(dict.fromkeys(tags))[:8], "description": desc[:160]}


@dataclass(frozen=True)
class StickerCandidate:
    url: str
    summary: str
    peer_id: str
    sender_id: str


def _safe_sticker_url(url: str) -> str:
    try:
        parsed = urlsplit(str(url or "").strip())
        host = (parsed.hostname or "").lower()
        if (
            parsed.scheme not in ("http", "https")
            or parsed.username
            or parsed.password
            or parsed.port not in (None, 80, 443)
            or parsed.fragment
            or any(ord(ch) < 33 or ch == "\\" for ch in url)
            or not any(host == d or host.endswith("." + d) for d in _APPROVED_DOMAINS)
        ):
            return ""
        return urlunsplit(("https", host, parsed.path, parsed.query, ""))
    except ValueError:
        return ""


def _is_sticker_image_segment(data: dict) -> bool:
    sub = data.get("subType")
    if sub is None:
        sub = data.get("sub_type")
    if str(sub or "").strip() == "1":
        return True
    summary = str(data.get("summary") or "")
    if "动画表情" in summary or "表情" in summary:
        return True
    filename = str(data.get("file") or data.get("url") or "").lower()
    if filename.endswith(".gif") or ".gif?" in filename:
        return True
    return False


def extract_sticker_candidates(event: object, settings: QQSettings) -> list[StickerCandidate]:
    """Inspect a raw OneBot v11 message event and return sticker URLs eligible for stealing."""
    if not isinstance(event, dict) or event.get("post_type") != "message":
        return []
    bot = qq_id(event.get("self_id"))
    sender = qq_id(event.get("user_id"))
    if not bot or bot != settings.bot_id or not sender or sender == bot:
        return []
    msg_type = str(event.get("message_type") or "")
    if msg_type == "group":
        group = qq_id(event.get("group_id"))
        if not group or group not in settings.group_ids:
            return []
        peer_id = f"group:{group}"
    elif msg_type == "private":
        if sender not in settings.allowed_peers:
            return []
        peer_id = sender
    else:
        return []

    body = event.get("message")
    if not isinstance(body, list):
        return []

    out: list[StickerCandidate] = []
    seen_urls: set[str] = set()
    for seg in body:
        if not isinstance(seg, dict):
            continue
        kind = str(seg.get("type") or "")
        data = seg.get("data")
        if not isinstance(data, dict):
            continue
        raw_url = ""
        summary = ""
        if kind == "mface":
            raw_url = str(data.get("url") or "")
            summary = str(data.get("summary") or "魔法表情")
        elif kind == "image" and _is_sticker_image_segment(data):
            raw_url = str(data.get("url") or data.get("https") or "")
            summary = str(data.get("summary") or "群聊梗图")
        else:
            continue
        safe = _safe_sticker_url(raw_url)
        if not safe or safe in seen_urls:
            continue
        seen_urls.add(safe)
        clean_summary = _SUMMARY_CLEAN_RE.sub("", summary).strip()[:40] or "群聊梗图"
        out.append(StickerCandidate(url=safe, summary=clean_summary, peer_id=peer_id, sender_id=sender))
        if len(out) >= 2:
            break
    return out


class EmojiStealer:
    """Rate-limited, deduplicated background sticker collector."""

    def __init__(
        self,
        *,
        cooldown_seconds: float = STEAL_COOLDOWN_SECONDS,
        daily_cap: int = MAX_DAILY_STEALS,
        downloader=None,
        classifier=None,
    ) -> None:
        self._cooldown = max(0.0, float(cooldown_seconds))
        self._daily_cap = max(1, int(daily_cap))
        self._downloader = downloader
        self._classifier = classifier
        self._lock = threading.Lock()
        self._last_peer_at: dict[str, float] = {}
        self._seen_urls: dict[str, float] = {}
        self._day_key = ""
        self._day_count = 0

    def _can_attempt(self, candidate: StickerCandidate, *, now: float | None = None) -> bool:
        stamp = time.monotonic() if now is None else now
        today = datetime.now().strftime("%Y-%m-%d")
        with self._lock:
            if self._day_key != today:
                self._day_key = today
                self._day_count = 0
            if self._day_count >= self._daily_cap:
                return False
            if candidate.url in self._seen_urls and stamp - self._seen_urls[candidate.url] < 3600:
                return False
            last = self._last_peer_at.get(candidate.peer_id, 0.0)
            if last and stamp - last < self._cooldown:
                return False
            self._last_peer_at[candidate.peer_id] = stamp
            self._seen_urls[candidate.url] = stamp
            if len(self._seen_urls) > 256:
                oldest = sorted(self._seen_urls.items(), key=lambda kv: kv[1])[:64]
                for key, _ in oldest:
                    self._seen_urls.pop(key, None)
            return True

    def _download(self, url: str) -> bytes:
        if self._downloader is not None:
            return self._downloader(url)
        from personai.platform_adapter import network

        def check_hop(current: str) -> str:
            safe = _safe_sticker_url(current)
            if not safe:
                raise ValueError("表情地址不在允许的 QQ 图片域名内")
            return safe

        return network.download(
            url,
            check=check_hop,
            max_bytes=MAX_STEAL_BYTES,
            max_redirects=3,
            timeout=15.0,
            connect_timeout=5.0,
        )

    def _classify_new(self, asset_id: str, summary: str = "") -> None:
        if self._classifier is not None:
            self._classifier(asset_id)
            return
        candidates = [c for c in qq_emoji.classification_candidates() if c.get("id") == asset_id]
        if not candidates:
            return
        try:
            from . import emoji_classification as ec

            if ec.availability().get("available"):
                report = ec.classify(ec.model_config(), candidates)
                if report.get("classified", 0) > 0:
                    _log.info("已为收录表情包完成视觉打标：%s", asset_id[:8])
                    return
                _log.warning("自动偷图视觉打标未成功（%s），改用摘要回退打标", asset_id[:8])
        except Exception as exc:  # noqa: BLE001
            _log.warning("自动偷图视觉打标跳过（%s），改用摘要回退打标", type(exc).__name__)
        # Ensure stolen stickers never stay invisible (`unclassified`) to search_emojis.
        remaining = [c for c in qq_emoji.classification_candidates() if c.get("id") == asset_id]
        if remaining:
            try:
                qq_emoji.apply_classification(
                    asset_id,
                    remaining[0]["revision"],
                    _fallback_labels(summary),
                )
                _log.info("已为收录表情包应用摘要标签：%s (%s)", summary or "群聊表情", asset_id[:8])
            except Exception as exc:  # noqa: BLE001
                _log.debug("摘要回退打标跳过：%s", type(exc).__name__)

    def steal_sync(self, candidate: StickerCandidate) -> dict:
        """Download, deduplicate, import, and auto-tag one sticker candidate."""
        if not self._can_attempt(candidate):
            return {"ok": False, "skipped": "rate_limited"}
        try:
            snap = qq_emoji.snapshot()
            if len(snap.get("items") or []) >= qq_emoji.MAX_ITEMS:
                return {"ok": False, "skipped": "library_full"}
            payload = self._download(candidate.url)
            if not payload:
                return {"ok": False, "skipped": "empty"}
            name = f"群友梗图·{candidate.summary}"[:60]
            saved = qq_emoji.import_image(payload, name)
            if saved.get("duplicate"):
                asset_id = str(saved.get("importedId") or "")
                if asset_id and self._classifier is None:
                    self._classify_new(asset_id, candidate.summary)
                return {"ok": True, "duplicate": True, "id": asset_id}
            with self._lock:
                self._day_count += 1
            asset_id = str(saved.get("importedId") or "")
            _log.info("已自动收录 QQ 表情包：%s (%s)", name, asset_id[:8])
            if asset_id:
                self._classify_new(asset_id, candidate.summary)
            return {"ok": True, "duplicate": False, "id": asset_id}
        except Exception as exc:  # noqa: BLE001
            _log.warning("自动收录 QQ 表情包跳过：%s", type(exc).__name__)
            return {"ok": False, "skipped": type(exc).__name__}

    def steal_async(self, candidates: list[StickerCandidate]) -> None:
        if not candidates:
            return
        candidate = candidates[0]
        threading.Thread(
            target=self.steal_sync,
            args=(candidate,),
            name="qq-emoji-steal",
            daemon=True,
        ).start()
