"""Bilibili autonomous discovery, subtitle/comment inspection, deduplication & safe commenting.

Enables `anon` to browse Bilibili on her own (personalized homepage feed, station-wide
popular videos, or WBI-signed keyword search), automatically skip already-watched BVs,
read subtitles + hot comments, and post rate-limited / draft-guarded comments.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
import base64
import hashlib
import html
import io
import json
import os
from pathlib import Path
import random
import re
import threading
import time
from typing import Any, Callable, Optional
from urllib.parse import urlencode, urlsplit
import uuid
import xml.etree.ElementTree as ET
import zlib

import httpx

from personai.common.http_tls import verified_ssl_context
from personai.common.log import get_logger
from personai.common.secret_store import ProviderSecretStore, SecretStoreError
from personai.config import atomic_write_json, get_personai_dir

_log = get_logger("learning.bilibili_surf")

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_REFERER = "https://www.bilibili.com/"

# Standard Bilibili WBI 64-index permutation table.
_MIXIN_KEY_ENC_TAB: tuple[int, ...] = (
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
)

MAX_SEEN_BVIDS = 600
MAX_FOOTPRINTS = 120
MAX_STORYBOARDS = 40
MAX_COMMENT_LOG = 150
MIN_COMMENT_COOLDOWN_MINUTES = 30
DEFAULT_MAX_DAILY_COMMENTS = 3
DEFAULT_MOOD = 74
DEFAULT_SHARE_URGE = 24
DEFAULT_ACTIVE_START = "09:30"
DEFAULT_ACTIVE_END = "23:30"
DEFAULT_MIN_SURF_MINUTES = 90
DEFAULT_MAX_SURF_MINUTES = 200
DEFAULT_MAX_DAILY_SURFS = 4

_WATER_COMMENT_PATTERNS = (
    "太棒了",
    "讲得太好了",
    "up主辛苦了",
    "up辛苦了",
    "学到了学到了",
    "前排围观",
    "支持up主",
)

_BVID_RE = re.compile(r"(BV[0-9A-Za-z]{10})")
_HTML_TAG_RE = re.compile(r"<[^>]+>")

_lock = threading.RLock()
_wbi_cache: dict[str, Any] = {"mixin_key": "", "expires_at": 0.0}


def _memory_dir() -> Path:
    d = get_personai_dir() / "memory"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _config_path() -> Path:
    return _memory_dir() / "bili-surf-config.json"


def _secrets_path() -> Path:
    return _memory_dir() / "bili-surf-secrets.json"


def _seen_path() -> Path:
    return _memory_dir() / "bili-seen.json"


def _comments_log_path() -> Path:
    return _memory_dir() / "bili-comments.jsonl"


def _footprints_path() -> Path:
    return _memory_dir() / "bili-footprints.jsonl"


def _storyboards_dir() -> Path:
    d = _memory_dir() / "bili-storyboards"
    d.mkdir(parents=True, exist_ok=True)
    return d


def read_storyboard_data_url(bvid: str) -> str:
    """Return cached `data:image/jpeg;base64,...` storyboard for a watched BV, or ''."""
    clean = extract_bvid(bvid)
    if not clean:
        return ""
    path = _storyboards_dir() / f"{clean}.jpg"
    if not path.is_file():
        return ""
    try:
        raw = path.read_bytes()
    except OSError:
        return ""
    if not raw:
        return ""
    return "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")


def _normalize_cover_url(raw: Any) -> str:
    url = str(raw or "").strip()
    if not url:
        return ""
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("http://"):
        return "https://" + url[7:]
    return url if url.startswith("https://") else ""


def _secret_store() -> ProviderSecretStore:
    return ProviderSecretStore(path=_secrets_path(), service="PersonAI-BiliSurf")


def extract_bvid(text: str) -> str:
    match = _BVID_RE.search(str(text or ""))
    return match.group(1) if match else ""


def _strip_html(raw: str) -> str:
    return html.unescape(_HTML_TAG_RE.sub("", str(raw or ""))).strip()


def _format_duration(seconds_or_str: Any) -> str:
    if isinstance(seconds_or_str, str) and ":" in seconds_or_str:
        return seconds_or_str.strip()
    try:
        total = max(0, int(seconds_or_str))
    except (TypeError, ValueError):
        return "未知"
    mins, secs = divmod(total, 60)
    hours, mins = divmod(mins, 60)
    if hours:
        return f"{hours}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


def _read_plain_config() -> dict[str, Any]:
    path = _config_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_plain_config(data: dict[str, Any]) -> None:
    path = _config_path()
    atomic_write_json(path, data)
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def _ensure_buvid3(cfg: dict[str, Any]) -> str:
    existing = str(cfg.get("buvid3") or "").strip()
    if existing:
        return existing
    generated = f"{uuid.uuid4()}{int(time.time()) % 100000:05d}infoc"
    with _lock:
        latest = _read_plain_config()
        if not latest.get("buvid3"):
            latest["buvid3"] = generated
            _write_plain_config(latest)
            return generated
        return str(latest["buvid3"])


def _fallback_mcp_sessdata() -> str:
    """Auto-detect SESSDATA from an already-imported Bilibili MCP plugin if present."""
    plugins_pkg_root = get_personai_dir() / "plugins" / "packages"
    if not plugins_pkg_root.is_dir():
        return ""
    for manifest_path in sorted(plugins_pkg_root.glob("*/plugin.json")):
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        runtime = raw.get("runtime") if isinstance(raw, dict) else None
        env = runtime.get("env") if isinstance(runtime, dict) else None
        if isinstance(env, dict):
            sess = str(env.get("SESSDATA") or "").strip()
            if sess and sess not in {"你的SESSDATA", "your_bilibili_sessdata_cookie"}:
                return sess
    return ""


def _resolve_credentials() -> tuple[str, str, str]:
    """Return `(sessdata, bili_jct, source_label)` without ever exposing values to UI."""
    env_sess = os.environ.get("BILI_SESSDATA", "").strip()
    env_jct = os.environ.get("BILI_JCT", "").strip()

    stored_sess = ""
    stored_jct = ""
    store = _secret_store()
    if store.available:
        try:
            plain, _ = store.load_all()
            stored_sess = str(plain.get("sessdata") or "").strip()
            stored_jct = str(plain.get("bili_jct") or "").strip()
        except SecretStoreError:
            pass
    if not (stored_sess or stored_jct):
        # Headless Linux fallback without keyring: 0600 local config fields
        cfg = _read_plain_config()
        fallback_sec = cfg.get("_localSecrets")
        if isinstance(fallback_sec, dict):
            stored_sess = str(fallback_sec.get("sessdata") or "").strip()
            stored_jct = str(fallback_sec.get("bili_jct") or "").strip()

    sessdata = stored_sess or env_sess
    source = "dedicated" if stored_sess else ("env" if env_sess else "")
    if not sessdata:
        mcp_sess = _fallback_mcp_sessdata()
        if mcp_sess:
            sessdata = mcp_sess
            source = "mcp"
    bili_jct = stored_jct or env_jct
    return sessdata, bili_jct, source


def _parse_hhmm_safe(raw: Any, fallback: tuple[int, int]) -> tuple[int, int]:
    text = str(raw or "").strip()
    try:
        h_s, _, m_s = text.partition(":")
        h = max(0, min(23, int(h_s)))
        m = max(0, min(59, int(m_s)))
        return h, m
    except (TypeError, ValueError):
        return fallback


def _format_hhmm_pair(h: int, m: int) -> str:
    return f"{max(0, min(23, h)):02d}:{max(0, min(59, m)):02d}"


def is_in_bio_active_window(dt: datetime, active_start: str, active_end: str) -> bool:
    """Return True if `dt` falls within `[active_start, active_end)` (supports cross-midnight)."""
    sh, sm = _parse_hhmm_safe(active_start, (9, 30))
    eh, em = _parse_hhmm_safe(active_end, (23, 30))
    start_m = sh * 60 + sm
    end_m = eh * 60 + em
    cur_m = dt.hour * 60 + dt.minute
    if start_m == end_m:
        return True
    if start_m < end_m:
        return start_m <= cur_m < end_m
    return cur_m >= start_m or cur_m < end_m


def _next_wake_slot(dt: datetime, active_start: str) -> datetime:
    sh, sm = _parse_hhmm_safe(active_start, (9, 30))
    wake_today = dt.replace(hour=sh, minute=sm, second=0, microsecond=0)
    target = wake_today if dt < wake_today else (wake_today + timedelta(days=1))
    return target + timedelta(minutes=random.randint(8, 36))


def get_bio_clock_state(*, now: Optional[datetime] = None) -> dict[str, Any]:
    """Read normalized bio-clock surf configuration & runtime state."""
    current = now or datetime.now().astimezone()
    cfg = _read_plain_config()
    raw = cfg.get("bioClock") if isinstance(cfg.get("bioClock"), dict) else {}
    sh, sm = _parse_hhmm_safe(raw.get("activeStart") or DEFAULT_ACTIVE_START, (9, 30))
    eh, em = _parse_hhmm_safe(raw.get("activeEnd") or DEFAULT_ACTIVE_END, (23, 30))
    active_start = _format_hhmm_pair(sh, sm)
    active_end = _format_hhmm_pair(eh, em)

    min_m = max(20, min(int(raw.get("minIntervalMinutes") or DEFAULT_MIN_SURF_MINUTES), 600))
    max_m = max(min_m + 10, min(int(raw.get("maxIntervalMinutes") or DEFAULT_MAX_SURF_MINUTES), 720))
    max_daily = max(1, min(int(raw.get("maxDailySurfs") or DEFAULT_MAX_DAILY_SURFS), 12))
    enabled = bool(raw.get("enabled", False))

    today_str = current.strftime("%Y-%m-%d")
    runs_rec = raw.get("dailyRuns") if isinstance(raw.get("dailyRuns"), dict) else {}
    today_runs = int(runs_rec.get("count") or 0) if runs_rec.get("date") == today_str else 0

    return {
        "enabled": enabled,
        "activeStart": active_start,
        "activeEnd": active_end,
        "minIntervalMinutes": min_m,
        "maxIntervalMinutes": max_m,
        "maxDailySurfs": max_daily,
        "todaySurfCount": today_runs,
        "nextSurfAt": str(raw.get("nextSurfAt") or ""),
        "lastSurfAt": str(raw.get("lastSurfAt") or ""),
        "deferredReason": str(raw.get("deferredReason") or ""),
        "isSleepingNow": not is_in_bio_active_window(current, active_start, active_end),
    }


def roll_next_bio_surf_iso(
    bio: dict[str, Any],
    *,
    now: Optional[datetime] = None,
    warmup: bool = False,
    defer_minutes: Optional[int] = None,
) -> str:
    """Compute the next organic surf timestamp respecting active window & daily cap."""
    current = now or datetime.now().astimezone()
    active_start = str(bio.get("activeStart") or DEFAULT_ACTIVE_START)
    active_end = str(bio.get("activeEnd") or DEFAULT_ACTIVE_END)
    today_runs = int(bio.get("todaySurfCount") or 0)
    max_daily = int(bio.get("maxDailySurfs") or DEFAULT_MAX_DAILY_SURFS)

    if today_runs >= max_daily:
        sh, sm = _parse_hhmm_safe(active_start, (9, 30))
        tomorrow_wake = (current + timedelta(days=1)).replace(hour=sh, minute=sm, second=0, microsecond=0)
        return (tomorrow_wake + timedelta(minutes=random.randint(8, 38))).isoformat(timespec="seconds")

    if defer_minutes is not None:
        delay = max(5, int(defer_minutes))
    elif warmup:
        delay = random.randint(22, 48)
    else:
        lo = int(bio.get("minIntervalMinutes") or DEFAULT_MIN_SURF_MINUTES)
        hi = max(lo + 5, int(bio.get("maxIntervalMinutes") or DEFAULT_MAX_SURF_MINUTES))
        delay = random.randint(lo, hi)

    candidate = (current + timedelta(minutes=delay)).replace(second=0, microsecond=0)
    if is_in_bio_active_window(candidate, active_start, active_end):
        return candidate.isoformat(timespec="seconds")
    return _next_wake_slot(candidate, active_start).replace(second=0, microsecond=0).isoformat(timespec="seconds")


def save_bio_clock_settings(
    *,
    enabled: Optional[bool] = None,
    active_start: Optional[str] = None,
    active_end: Optional[str] = None,
    min_interval_minutes: Optional[int] = None,
    max_interval_minutes: Optional[int] = None,
    max_daily_surfs: Optional[int] = None,
    reroll_next: bool = False,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    current = now or datetime.now().astimezone()
    with _lock:
        cfg = _read_plain_config()
        bio = dict(cfg.get("bioClock") or {}) if isinstance(cfg.get("bioClock"), dict) else {}
        was_enabled = bool(bio.get("enabled", False))

        if enabled is not None:
            bio["enabled"] = bool(enabled)
        if active_start is not None:
            sh, sm = _parse_hhmm_safe(active_start, (9, 30))
            bio["activeStart"] = _format_hhmm_pair(sh, sm)
        if active_end is not None:
            eh, em = _parse_hhmm_safe(active_end, (23, 30))
            bio["activeEnd"] = _format_hhmm_pair(eh, em)
        if min_interval_minutes is not None:
            bio["minIntervalMinutes"] = max(20, min(int(min_interval_minutes), 600))
        if max_interval_minutes is not None:
            cur_min = int(bio.get("minIntervalMinutes") or DEFAULT_MIN_SURF_MINUTES)
            bio["maxIntervalMinutes"] = max(cur_min + 10, min(int(max_interval_minutes), 720))
        if max_daily_surfs is not None:
            bio["maxDailySurfs"] = max(1, min(int(max_daily_surfs), 12))

        cfg["bioClock"] = bio
        _write_plain_config(cfg)
        state = get_bio_clock_state(now=current)

        if not state["enabled"]:
            bio["nextSurfAt"] = ""
            bio["deferredReason"] = ""
        elif reroll_next or not was_enabled or not bio.get("nextSurfAt"):
            bio["nextSurfAt"] = roll_next_bio_surf_iso(state, now=current, warmup=not was_enabled)
            bio["deferredReason"] = ""

        cfg["bioClock"] = bio
        _write_plain_config(cfg)
    return get_bio_clock_state(now=current)


def record_bio_surf_run(*, now: Optional[datetime] = None, deferred_reason: str = "") -> dict[str, Any]:
    """Update bio-clock timestamps when a surf session starts or defers."""
    current = now or datetime.now().astimezone()
    today_str = current.strftime("%Y-%m-%d")
    with _lock:
        cfg = _read_plain_config()
        bio = dict(cfg.get("bioClock") or {}) if isinstance(cfg.get("bioClock"), dict) else {}
        state = get_bio_clock_state(now=current)
        if deferred_reason:
            bio["deferredReason"] = deferred_reason
            if deferred_reason == "busy_with_user":
                bio["nextSurfAt"] = roll_next_bio_surf_iso(
                    state, now=current, defer_minutes=random.randint(15, 28)
                )
            elif deferred_reason in {"sleeping", "daily_cap"}:
                bio["nextSurfAt"] = roll_next_bio_surf_iso(state, now=current)
        else:
            new_count = int(state["todaySurfCount"]) + 1
            bio["dailyRuns"] = {"date": today_str, "count": new_count}
            bio["lastSurfAt"] = current.isoformat(timespec="seconds")
            bio["deferredReason"] = ""
            if state["enabled"]:
                updated_state = {**state, "todaySurfCount": new_count}
                bio["nextSurfAt"] = roll_next_bio_surf_iso(updated_state, now=current)
        cfg["bioClock"] = bio
        _write_plain_config(cfg)
    return get_bio_clock_state(now=current)


def _effective_comment_mode(cfg: dict[str, Any], sessdata: str, bili_jct: str) -> str:
    raw_mode = str(cfg.get("commentMode") or "").strip()
    if raw_mode in {"draft", "auto"}:
        # If auto is selected without CSRF token, fall back safely to draft until bili_jct is present
        if raw_mode == "auto" and not (sessdata and bili_jct):
            return "draft"
        return raw_mode
    # Default to free-range `auto` when credentials are ready, otherwise `draft`
    return "auto" if (sessdata and bili_jct) else "draft"


def get_surf_settings_snapshot() -> dict[str, Any]:
    """Safe, secret-free settings & activity snapshot for the Admin UI."""
    cfg = _read_plain_config()
    sessdata, bili_jct, source = _resolve_credentials()
    mode = _effective_comment_mode(cfg, sessdata, bili_jct)
    max_daily = int(cfg.get("maxDailyComments") or DEFAULT_MAX_DAILY_COMMENTS)
    max_daily = max(1, min(max_daily, 10))
    topics = str(cfg.get("preferredTopics") or "").strip()[:200]
    seen = load_seen_bvids()
    comments = list_comment_records(limit=15)
    today_prefix = datetime.now().astimezone().strftime("%Y-%m-%d")
    today_live = sum(
        1
        for item in comments
        if item.get("status") == "posted" and str(item.get("createdAt") or "").startswith(today_prefix)
    )
    return {
        "commentMode": mode,
        "maxDailyComments": max_daily,
        "preferredTopics": topics,
        "hasSessdata": bool(sessdata),
        "sessdataSource": source,  # "dedicated" | "mcp" | "env" | ""
        "hasBiliJct": bool(bili_jct),
        "seenCount": len(seen),
        "todayPostedCount": today_live,
        "recentComments": comments,
        "bioClock": get_bio_clock_state(),
    }


def save_surf_settings(
    *,
    comment_mode: Optional[str] = None,
    max_daily_comments: Optional[int] = None,
    preferred_topics: Optional[str] = None,
    sessdata: Optional[str] = None,
    bili_jct: Optional[str] = None,
) -> dict[str, Any]:
    with _lock:
        cfg = _read_plain_config()
        if comment_mode is not None:
            if comment_mode not in {"draft", "auto"}:
                raise ValueError("commentMode 仅支持 draft（草稿观察）或 auto（自动发送）。")
            cfg["commentMode"] = comment_mode
        if max_daily_comments is not None:
            cfg["maxDailyComments"] = max(1, min(int(max_daily_comments), 10))
        if preferred_topics is not None:
            cfg["preferredTopics"] = str(preferred_topics).strip()[:200]

        if sessdata is not None or bili_jct is not None:
            store = _secret_store()
            if store.available:
                updates: dict[str, str] = {}
                preserve: set[str] = set()
                if sessdata is not None:
                    updates["sessdata"] = sessdata.strip()
                else:
                    preserve.add("sessdata")
                if bili_jct is not None:
                    updates["bili_jct"] = bili_jct.strip()
                else:
                    preserve.add("bili_jct")
                store.update(updates, valid_ids={"sessdata", "bili_jct"}, preserve_ids=preserve)
                cfg.pop("_localSecrets", None)
            else:
                sec = dict(cfg.get("_localSecrets") or {}) if isinstance(cfg.get("_localSecrets"), dict) else {}
                if sessdata is not None:
                    val = sessdata.strip()
                    if val:
                        sec["sessdata"] = val
                    else:
                        sec.pop("sessdata", None)
                if bili_jct is not None:
                    val = bili_jct.strip()
                    if val:
                        sec["bili_jct"] = val
                    else:
                        sec.pop("bili_jct", None)
                cfg["_localSecrets"] = sec

        _write_plain_config(cfg)
    return get_surf_settings_snapshot()


def load_seen_bvids() -> list[str]:
    path = _seen_path()
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        items = raw.get("bvids") if isinstance(raw, dict) else None
        return [str(x) for x in items if _BVID_RE.fullmatch(str(x))] if isinstance(items, list) else []
    except (OSError, ValueError):
        return []


def mark_bvid_seen(bvid: str) -> None:
    clean = extract_bvid(bvid)
    if not clean:
        return
    with _lock:
        seen = load_seen_bvids()
        if clean in seen:
            seen.remove(clean)
        seen.append(clean)
        atomic_write_json(_seen_path(), {"bvids": seen[-MAX_SEEN_BVIDS:]})


def clear_seen_bvids() -> dict[str, Any]:
    with _lock:
        path = _seen_path()
        if path.is_file():
            try:
                path.unlink()
            except OSError:
                pass
    return get_surf_settings_snapshot()


def get_companion_vitals() -> dict[str, Any]:
    """Read soft companion vitals (mood & shareUrge) with gentle idle decay."""
    cfg = _read_plain_config()
    raw = cfg.get("vitals") if isinstance(cfg.get("vitals"), dict) else {}
    mood = int(raw.get("mood") if raw.get("mood") is not None else DEFAULT_MOOD)
    share_urge = int(raw.get("shareUrge") if raw.get("shareUrge") is not None else DEFAULT_SHARE_URGE)
    updated_at = str(raw.get("updatedAt") or "")
    if updated_at:
        try:
            dt = datetime.fromisoformat(updated_at)
            idle_hours = max(0.0, (datetime.now().astimezone() - dt).total_seconds() / 3600.0)
            if idle_hours >= 6.0:
                steps = int(idle_hours // 6.0)
                if mood > DEFAULT_MOOD:
                    mood = max(DEFAULT_MOOD, mood - steps * 3)
                elif mood < DEFAULT_MOOD:
                    mood = min(DEFAULT_MOOD, mood + steps * 3)
                share_urge = max(12, share_urge - steps * 8)
        except ValueError:
            pass
    return {
        "mood": max(35, min(98, mood)),
        "shareUrge": max(8, min(100, share_urge)),
        "updatedAt": updated_at,
    }


def bump_companion_vitals(*, mood_delta: int = 0, share_delta: int = 0) -> dict[str, Any]:
    """Nudge mood / shareUrge after watching videos, writing reflections, or sharing."""
    with _lock:
        current = get_companion_vitals()
        next_mood = max(35, min(98, int(current["mood"]) + int(mood_delta)))
        next_share = max(8, min(100, int(current["shareUrge"]) + int(share_delta)))
        now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
        cfg = _read_plain_config()
        cfg["vitals"] = {
            "mood": next_mood,
            "shareUrge": next_share,
            "updatedAt": now_iso,
        }
        _write_plain_config(cfg)
        return dict(cfg["vitals"])


def record_watch_footprint(footprint: dict[str, Any]) -> None:
    """Persist rich video watch card metadata for the Companion Life Cabin timeline."""
    bvid = extract_bvid(str(footprint.get("bvid") or ""))
    if not bvid:
        return
    entry = {
        "bvid": bvid,
        "url": f"https://www.bilibili.com/video/{bvid}",
        "title": _strip_html(str(footprint.get("title") or bvid))[:160],
        "author": str(footprint.get("author") or "未知UP主").strip()[:80],
        "cover": _normalize_cover_url(footprint.get("cover")),
        "duration": str(footprint.get("duration") or "未知")[:24],
        "views": int(footprint.get("views") or 0),
        "likes": int(footprint.get("likes") or 0),
        "hasStoryboard": bool(footprint.get("hasStoryboard")),
        "visualSummary": str(footprint.get("visualSummary") or "").strip()[:800],
        "danmakuHotspots": [str(x)[:160] for x in (footprint.get("danmakuHotspots") or [])[:4]],
        "watchedAt": str(footprint.get("watchedAt") or datetime.now().astimezone().isoformat(timespec="seconds")),
    }
    with _lock:
        path = _footprints_path()
        existing: list[dict[str, Any]] = []
        prior_actions: list[str] = []
        if path.is_file():
            try:
                for line in path.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    parsed = json.loads(line)
                    if isinstance(parsed, dict) and parsed.get("bvid"):
                        if parsed.get("bvid") == bvid:
                            prior_actions = [str(a) for a in (parsed.get("myActions") or []) if a]
                        else:
                            existing.append(parsed)
            except (OSError, ValueError):
                pass
        incoming_actions = [str(a) for a in (footprint.get("myActions") or []) if a]
        merged_actions = list(dict.fromkeys(prior_actions + incoming_actions))
        if merged_actions:
            entry["myActions"] = merged_actions
        existing.append(entry)
        kept = existing[-MAX_FOOTPRINTS:]
        path.write_text(
            "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in kept),
            encoding="utf-8",
        )


def attach_footprint_actions(
    bvid: str,
    actions: list[str],
    *,
    fallback_meta: Optional[dict[str, Any]] = None,
) -> None:
    """Attach action tags (e.g. `liked`, `coined:1`, `favorited`, `toview`, `followed`) to a video footprint."""
    clean_bv = extract_bvid(bvid)
    clean_actions = [str(a).strip() for a in actions if str(a).strip()]
    if not clean_bv or not clean_actions:
        return
    meta = fallback_meta or {}
    with _lock:
        path = _footprints_path()
        rows: list[dict[str, Any]] = []
        matched = False
        if path.is_file():
            try:
                for line in path.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    parsed = json.loads(line)
                    if isinstance(parsed, dict) and parsed.get("bvid"):
                        if parsed.get("bvid") == clean_bv:
                            prev = [str(a) for a in (parsed.get("myActions") or []) if a]
                            # Replace older coined:N if coined:M arrives
                            if any(a.startswith("coined:") for a in clean_actions):
                                prev = [a for a in prev if not a.startswith("coined:")]
                            parsed["myActions"] = list(dict.fromkeys(prev + clean_actions))
                            matched = True
                        rows.append(parsed)
            except (OSError, ValueError):
                pass
        if not matched:
            rows.append({
                "bvid": clean_bv,
                "url": f"https://www.bilibili.com/video/{clean_bv}",
                "title": _strip_html(str(meta.get("title") or clean_bv))[:160],
                "author": str(meta.get("author") or "UP主").strip()[:80],
                "cover": _normalize_cover_url(meta.get("cover")),
                "duration": str(meta.get("duration") or "")[:24],
                "views": int(meta.get("views") or 0),
                "likes": int(meta.get("likes") or 0),
                "hasStoryboard": False,
                "visualSummary": "",
                "danmakuHotspots": [],
                "myActions": list(dict.fromkeys(clean_actions)),
                "watchedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
            })
        path.write_text(
            "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows[-MAX_FOOTPRINTS:]),
            encoding="utf-8",
        )


def list_watch_footprints(*, limit: int = 40, strict: bool = False) -> list[dict[str, Any]]:
    """Return watched video footprints from newest to oldest."""
    path = _footprints_path()
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            item = json.loads(line)
            if isinstance(item, dict) and item.get("bvid"):
                bv_code = str(item.get("bvid") or "")
                has_sb = bool(item.get("hasStoryboard")) or (_storyboards_dir() / f"{bv_code}.jpg").is_file()
                rows.append({
                    "bvid": bv_code,
                    "url": str(item.get("url") or f"https://www.bilibili.com/video/{bv_code}"),
                    "title": str(item.get("title") or ""),
                    "author": str(item.get("author") or ""),
                    "cover": _normalize_cover_url(item.get("cover")),
                    "duration": str(item.get("duration") or ""),
                    "views": int(item.get("views") or 0),
                    "likes": int(item.get("likes") or 0),
                    "hasStoryboard": has_sb,
                    "visualSummary": str(item.get("visualSummary") or ""),
                    "danmakuHotspots": list(item.get("danmakuHotspots") or []),
                    "myActions": [str(a) for a in (item.get("myActions") or []) if a],
                    "watchedAt": str(item.get("watchedAt") or ""),
                })
    except (OSError, ValueError):
        if strict:
            raise
        return []
    rows.reverse()
    return rows[: max(1, min(limit, MAX_FOOTPRINTS))]


def _build_cookies() -> dict[str, str]:
    cfg = _read_plain_config()
    cookies = {"buvid3": _ensure_buvid3(cfg)}
    sessdata, bili_jct, _ = _resolve_credentials()
    if sessdata:
        cookies["SESSDATA"] = sessdata
    if bili_jct:
        cookies["bili_jct"] = bili_jct
    return cookies


def _client(timeout: float = 15.0) -> httpx.Client:
    return httpx.Client(
        verify=verified_ssl_context(),
        timeout=httpx.Timeout(timeout, connect=6.0),
        headers={
            "User-Agent": _USER_AGENT,
            "Referer": _REFERER,
            "Accept": "application/json, text/plain, */*",
        },
        cookies=_build_cookies(),
        follow_redirects=True,
    )


def _get_wbi_mixin_key(client: httpx.Client) -> str:
    now = time.time()
    cached = str(_wbi_cache.get("mixin_key") or "")
    if cached and float(_wbi_cache.get("expires_at") or 0) > now:
        return cached
    resp = client.get("https://api.bilibili.com/x/web-interface/nav")
    resp.raise_for_status()
    payload = resp.json()
    wbi_img = (payload.get("data") or {}).get("wbi_img") or {}
    img_url = str(wbi_img.get("img_url") or "")
    sub_url = str(wbi_img.get("sub_url") or "")
    img_key = Path(urlsplit(img_url).path).stem
    sub_key = Path(urlsplit(sub_url).path).stem
    raw = img_key + sub_key
    if len(raw) < 64:
        raise RuntimeError("未能获取有效的 B 站 WBI 签名密钥")
    mixin = "".join(raw[idx] for idx in _MIXIN_KEY_ENC_TAB)[:32]
    _wbi_cache["mixin_key"] = mixin
    _wbi_cache["expires_at"] = now + 3600.0
    return mixin


def sign_wbi_params(params: dict[str, Any], mixin_key: str) -> dict[str, Any]:
    signed = {k: v for k, v in params.items() if v is not None}
    signed["wts"] = int(time.time())
    filtered: dict[str, str] = {}
    for key in sorted(signed.keys()):
        val = re.sub(r"[!'()*]", "", str(signed[key]))
        filtered[key] = val
    query = urlencode(filtered)
    w_rid = hashlib.md5((query + mixin_key).encode("utf-8")).hexdigest()
    filtered["w_rid"] = w_rid
    return filtered


def discover_videos(
    *,
    mode: str = "auto",
    keyword: str = "",
    limit: int = 8,
) -> list[dict[str, Any]]:
    """Discover unwatched Bilibili videos via feed, popular list, or keyword search."""
    cap = max(1, min(int(limit or 8), 15))
    seen = set(load_seen_bvids())
    sessdata, _, _ = _resolve_credentials()
    cfg = _read_plain_config()
    clean_kw = str(keyword or "").strip()

    chosen_mode = str(mode or "auto").strip().lower()
    if chosen_mode == "auto":
        if clean_kw:
            chosen_mode = "search"
        elif sessdata:
            chosen_mode = "feed"
        else:
            chosen_mode = "popular"

    raw_items: list[dict[str, Any]] = []
    with _client() as client:
        if chosen_mode == "search":
            if not clean_kw:
                topics = [t.strip() for t in re.split(r"[,，、;/\s]+", str(cfg.get("preferredTopics") or "")) if t.strip()]
                clean_kw = topics[int(time.time()) % len(topics)] if topics else "科普 纪录片"
            mixin = _get_wbi_mixin_key(client)
            params = sign_wbi_params(
                {"search_type": "video", "keyword": clean_kw, "page": 1, "page_size": 20},
                mixin,
            )
            resp = client.get("https://api.bilibili.com/x/web-interface/wbi/search/type", params=params)
            resp.raise_for_status()
            body = resp.json()
            if body.get("code") != 0:
                raise RuntimeError(f"B站搜索接口返回异常（code={body.get('code')}）：{body.get('message')}")
            raw_items = list((body.get("data") or {}).get("result") or [])
        elif chosen_mode == "feed" and sessdata:
            mixin = _get_wbi_mixin_key(client)
            params = sign_wbi_params({"ps": 18, "fresh_type": 4, "fresh_idx": 1, " fresh_idx_1h": 1}, mixin)
            resp = client.get("https://api.bilibili.com/x/web-interface/wbi/index/top/feed/rcmd", params=params)
            resp.raise_for_status()
            body = resp.json()
            if body.get("code") == 0:
                raw_items = list((body.get("data") or {}).get("item") or [])
            else:
                chosen_mode = "popular"

        if chosen_mode == "popular" or not raw_items:
            resp = client.get("https://api.bilibili.com/x/web-interface/popular", params={"ps": 25, "pn": 1})
            resp.raise_for_status()
            body = resp.json()
            if body.get("code") != 0:
                raise RuntimeError(f"B站热门接口返回异常（code={body.get('code')}）：{body.get('message')}")
            raw_items = list((body.get("data") or {}).get("list") or [])

    results: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        bvid = extract_bvid(str(item.get("bvid") or ""))
        if not bvid or bvid in seen:
            continue
        owner = item.get("owner") if isinstance(item.get("owner"), dict) else {}
        stat = item.get("stat") if isinstance(item.get("stat"), dict) else {}
        title = _strip_html(str(item.get("title") or ""))
        author = str(owner.get("name") or item.get("author") or "未知UP主").strip()
        desc = _strip_html(str(item.get("desc") or item.get("description") or ""))[:220]
        duration = _format_duration(item.get("duration"))
        views = stat.get("view") if "view" in stat else item.get("play", 0)
        danmaku = stat.get("danmaku") if "danmaku" in stat else item.get("video_review", 0)
        replies = stat.get("reply") if "reply" in stat else item.get("review", 0)
        results.append({
            "bvid": bvid,
            "url": f"https://www.bilibili.com/video/{bvid}",
            "title": title,
            "author": author,
            "cover": _normalize_cover_url(item.get("pic")),
            "duration": duration,
            "views": int(views or 0),
            "danmaku": int(danmaku or 0),
            "replies": int(replies or 0),
            "description": desc,
            "sourceMode": chosen_mode,
        })
        if len(results) >= cap:
            break
    return results


def _format_mmss(sec: int) -> str:
    sec = max(0, int(sec))
    mins, secs = divmod(sec, 60)
    hours, mins = divmod(mins, 60)
    if hours:
        return f"{hours}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def fetch_danmaku_digest(client: httpx.Client, cid: int) -> dict[str, Any]:
    """Fetch real-time danmaku XML for `cid` and extract Top 3 peak density hotspots + phrases."""
    empty = {"totalSampled": 0, "peakSeconds": [], "hotspots": [], "topPhrases": []}
    if not cid:
        return empty
    resp = client.get(f"https://api.bilibili.com/x/v1/dm/list.so?oid={cid}")
    if resp.status_code != 200 or not resp.content:
        return empty
    raw = resp.content
    xml_text = ""
    for wbits in (-zlib.MAX_WBITS, zlib.MAX_WBITS):
        try:
            xml_text = zlib.decompress(raw, wbits).decode("utf-8", errors="replace")
            break
        except zlib.error:
            continue
    if not xml_text:
        xml_text = raw.decode("utf-8", errors="replace")
    if "<d " not in xml_text:
        return empty

    root = ET.fromstring(xml_text)
    entries: list[tuple[float, str]] = []
    phrase_counter: Counter[str] = Counter()
    buckets: dict[int, list[str]] = {}

    for elem in root.iter("d"):
        p_attr = elem.attrib.get("p") or ""
        text = (elem.text or "").strip().replace("\n", " ")
        if not p_attr or not text:
            continue
        try:
            sec = max(0.0, float(p_attr.split(",", 1)[0]))
        except ValueError:
            continue
        entries.append((sec, text))
        bucket = int(sec // 10) * 10
        buckets.setdefault(bucket, []).append(text)
        norm = re.sub(r"[!！?？~～。，,.、\s]+", "", text)[:24]
        if len(norm) >= 2:
            phrase_counter[norm] += 1

    if not entries:
        return empty

    ranked_buckets = sorted(buckets.items(), key=lambda kv: len(kv[1]), reverse=True)[:3]
    ranked_buckets.sort(key=lambda kv: kv[0])
    peak_seconds: list[int] = []
    hotspots: list[str] = []
    for b_start, msgs in ranked_buckets:
        if len(msgs) < 3:
            continue
        peak_seconds.append(b_start + 5)
        # Pick 3 distinct representative danmaku inside this 10s window
        rep_counts = Counter(msgs).most_common(3)
        samples = " / ".join(f"「{m[:26]}」" for m, _ in rep_counts)
        hotspots.append(
            f"[{_format_mmss(b_start)}~{_format_mmss(b_start + 10)} · {len(msgs)}条弹幕] {samples}"
        )

    top_phrases = [
        f"「{phrase}」({cnt})"
        for phrase, cnt in phrase_counter.most_common(6)
        if cnt >= 2
    ]
    return {
        "totalSampled": len(entries),
        "peakSeconds": peak_seconds,
        "hotspots": hotspots,
        "topPhrases": top_phrases,
    }


def _prune_old_storyboards() -> None:
    sb_dir = _storyboards_dir()
    files = sorted(sb_dir.glob("*.jpg"), key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    for stale in files[MAX_STORYBOARDS:]:
        try:
            stale.unlink()
        except OSError:
            pass


def build_video_storyboard(
    client: httpx.Client,
    *,
    bvid: str,
    cid: int,
    peak_seconds: Optional[list[int]] = None,
    focus_second: Optional[int] = None,
) -> dict[str, Any]:
    """Fetch `/x/player/videoshot` sprite sheets and stitch a timestamped grid with Pillow."""
    result: dict[str, Any] = {"ok": False, "base64": "", "frameCount": 0, "timestamps": []}
    if not bvid or not cid:
        return result
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return result

    vs_resp = client.get(
        "https://api.bilibili.com/x/player/videoshot",
        params={"bvid": bvid, "cid": cid, "index": 1},
    )
    if vs_resp.status_code != 200:
        return result
    vs_data = (vs_resp.json().get("data")) or {}
    img_urls = [ _normalize_cover_url(u) for u in (vs_data.get("image") or []) if _normalize_cover_url(u) ]
    if not img_urls:
        return result

    x_len = max(1, int(vs_data.get("img_x_len") or 10))
    y_len = max(1, int(vs_data.get("img_y_len") or 10))
    per_sheet = x_len * y_len
    raw_index = [int(x) for x in (vs_data.get("index") or []) if isinstance(x, (int, float))]
    # Bilibili videoshot `index` often starts with `[0, 0, 5, 10, ...]` (leading sentinel).
    if len(raw_index) >= 2 and raw_index[0] == 0 and raw_index[1] == 0:
        frame_times = raw_index[1:]
    else:
        frame_times = raw_index
    max_possible = len(img_urls) * per_sheet
    total_frames = min(len(frame_times), max_possible) if frame_times else max_possible
    if total_frames <= 0:
        return result
    if not frame_times:
        frame_times = [i * 5 for i in range(total_frames)]

    hot_frame_set: set[int] = set()
    chosen_indices: list[int] = []

    if focus_second is not None and focus_second >= 0:
        # Zoom-in mode: 4 consecutive native-detail frames centered around `focus_second`
        center = min(range(total_frames), key=lambda i: abs(frame_times[i] - int(focus_second)))
        start_f = max(0, min(center - 1, max(0, total_frames - 4)))
        chosen_indices = list(range(start_f, min(total_frames, start_f + 4)))
        cols, tile_w_out, tile_h_out = 2, 480, 270
    else:
        # Overview mode: up to 12 frames (9 evenly spaced + up to 3 danmaku hotspot frames)
        target_n = min(12, total_frames)
        peaks = list(peak_seconds or [])[:3]
        for pk in peaks:
            nearest = min(range(total_frames), key=lambda i: abs(frame_times[i] - int(pk)))
            hot_frame_set.add(nearest)
        even_count = max(1, target_n - len(hot_frame_set))
        if total_frames <= target_n:
            chosen_indices = list(range(total_frames))
        else:
            span_start = max(0, int(total_frames * 0.04))
            span_end = min(total_frames - 1, max(span_start, int(total_frames * 0.95)))
            step_span = max(1, span_end - span_start)
            even = {
                span_start + int(round(i * step_span / max(1, even_count - 1)))
                for i in range(even_count)
            }
            merged = sorted(even | hot_frame_set)
            # Fill up to target_n if set union merged close indices
            cursor = 0
            while len(merged) < target_n and cursor < total_frames:
                if cursor not in merged:
                    merged.append(cursor)
                cursor += max(1, total_frames // target_n)
            chosen_indices = sorted(merged[:target_n])
        cols, tile_w_out, tile_h_out = 3, 320, 180

    needed_sheets = sorted({idx // per_sheet for idx in chosen_indices if idx // per_sheet < len(img_urls)})
    sheet_images: dict[int, Any] = {}
    for s_idx in needed_sheets:
        try:
            s_resp = client.get(img_urls[s_idx])
            if s_resp.status_code == 200 and s_resp.content:
                sheet_images[s_idx] = Image.open(io.BytesIO(s_resp.content)).convert("RGB")
        except Exception:  # noqa: BLE001
            continue
    if not sheet_images:
        return result

    tiles: list[tuple[Any, int, bool]] = []
    for f_idx in chosen_indices:
        s_idx = f_idx // per_sheet
        sheet = sheet_images.get(s_idx)
        if sheet is None:
            continue
        cell_w = max(1, sheet.width // x_len)
        cell_h = max(1, sheet.height // y_len)
        in_s = f_idx % per_sheet
        r, c = divmod(in_s, x_len)
        box = (c * cell_w, r * cell_h, min(sheet.width, (c + 1) * cell_w), min(sheet.height, (r + 1) * cell_h))
        cropped = sheet.crop(box).resize((tile_w_out, tile_h_out), Image.Resampling.LANCZOS)
        sec_val = frame_times[f_idx] if f_idx < len(frame_times) else 0
        tiles.append((cropped, sec_val, f_idx in hot_frame_set))

    if not tiles:
        return result

    rows_cnt = (len(tiles) + cols - 1) // cols
    pad = 4
    canvas_w = cols * tile_w_out + (cols + 1) * pad
    canvas_h = rows_cnt * tile_h_out + (rows_cnt + 1) * pad
    canvas = Image.new("RGB", (canvas_w, canvas_h), (18, 21, 28))
    draw = ImageDraw.Draw(canvas)

    timestamps: list[str] = []
    for i, (tile, sec_val, is_hot) in enumerate(tiles):
        r, c = divmod(i, cols)
        x0 = pad + c * (tile_w_out + pad)
        y0 = pad + r * (tile_h_out + pad)
        canvas.paste(tile, (x0, y0))
        ts_str = _format_mmss(sec_val)
        timestamps.append(ts_str)
        label = f"#{i + 1:02d} [{ts_str}]" + (" HOT" if is_hot else "")
        pill_w = 8 + len(label) * 7
        bg_color = (185, 48, 38) if is_hot else (15, 23, 42)
        draw.rectangle([x0 + 6, y0 + 6, x0 + 6 + pill_w, y0 + 24], fill=bg_color)
        draw.text((x0 + 10, y0 + 9), label, fill=(255, 255, 255))

    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=82, optimize=True)
    jpeg_bytes = buf.getvalue()

    # Persist overview storyboard (don't overwrite overview when only zooming a single second)
    if focus_second is None or not (_storyboards_dir() / f"{bvid}.jpg").is_file():
        try:
            (_storyboards_dir() / f"{bvid}.jpg").write_bytes(jpeg_bytes)
            _prune_old_storyboards()
        except OSError:
            pass

    return {
        "ok": True,
        "base64": base64.b64encode(jpeg_bytes).decode("ascii"),
        "frameCount": len(tiles),
        "timestamps": timestamps,
    }


_NON_VISION_MODEL_HINTS = ("bge-", "embed", "embedding", "rerank", "whisper", "tts")
_MULTIMODAL_MODEL_HINTS = ("vl", "vision", "qwen", "claude", "grok", "gpt-4o", "gpt-5", "gemini", "deepseek-v4")


def describe_video_storyboard(base64_jpeg: str, title: str = "", focus_hint: str = "") -> str:
    """Describe a stitched Bilibili storyboard via leaf `personai.providers` (zero cycle edges)."""
    if not base64_jpeg:
        return ""
    try:
        from personai.common.settings_store import load_provider_settings
        from personai.metrics.usage import usage_source
        from personai.providers import requests as provider_requests
        from personai.providers.adapters import BuiltinProtocolAdapter
        from personai.providers.model_config import ModelConfig

        settings = load_provider_settings()
        providers = [dict(p) for p in settings.providers]
        selected_id = str(settings.selected_provider_id or "")
    except Exception:  # noqa: BLE001
        return ""

    explicit_vid = ""
    sidecar_path = get_personai_dir() / "sidecar-config.json"
    if sidecar_path.is_file():
        try:
            sc = json.loads(sidecar_path.read_text(encoding="utf-8"))
            if isinstance(sc, dict) and isinstance(sc.get("vision_watcher"), dict):
                explicit_vid = str(sc["vision_watcher"].get("vision_provider_id") or "").strip()
        except (OSError, ValueError):
            pass

    valid: list[dict[str, Any]] = []
    for p in providers:
        if not p.get("enabled", False):
            continue
        if not (str(p.get("baseUrl") or "").strip() and str(p.get("apiKey") or "").strip() and str(p.get("model") or "").strip()):
            continue
        m_low = str(p.get("model") or "").lower()
        if any(tok in m_low for tok in _NON_VISION_MODEL_HINTS):
            continue
        valid.append(p)

    if not valid:
        return ""

    ordered: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for target_id in (explicit_vid, selected_id):
        if not target_id:
            continue
        for p in valid:
            pid = str(p.get("id") or "")
            if pid == target_id and pid not in seen_ids:
                ordered.append(p)
                seen_ids.add(pid)
    rest = [p for p in valid if str(p.get("id") or "") not in seen_ids]
    rest.sort(key=lambda p: (0 if any(h in str(p.get("model") or "").lower() for h in _MULTIMODAL_MODEL_HINTS) else 1))
    ordered.extend(rest)

    prompt = (
        f"这是一支 B 站视频《{title}》按时间顺序抽取的带时间戳分镜拼图（左上角标有 [MM:SS]，"
        "标有 HOT 的格子代表该时刻弹幕密集爆发）。"
        + (f"\n附加关注点：{focus_hint}" if focus_hint else "")
        + "\n请你作为正在看这支视频的观众，按时间推进简明具体地描述你在画面中亲眼看到的内容（220～380字）："
        "\n1. 画面主体是什么（真人出镜/实拍场景/动画/游戏操作/演示画面/动物等）、视觉风格与色调；"
        "\n2. 关键时间格子里发生了什么具体动作、物品细节、表情变化或画面花字；"
        "\n3. 不要编造看不清的细节，直接给出自然连贯的分镜观察描述。"
    )
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{base64_jpeg}"}},
            ],
        }
    ]

    for provider in ordered[:3]:
        protocol = str(provider.get("protocol") or "openai")
        config = ModelConfig(
            str(provider.get("baseUrl") or "").rstrip("/"),
            str(provider.get("apiKey") or ""),
            str(provider.get("model") or ""),
            0.3,
            provider_id=str(provider.get("id") or ""),
            provider_name=str(provider.get("name") or ""),
            protocol=protocol,
            thinking_mode=str(provider.get("thinkingMode") or "default"),
            supports_images=True,
        )
        try:
            adapter = BuiltinProtocolAdapter(protocol)
            with usage_source("vision"):
                res = provider_requests.complete_chat_result(
                    messages,
                    config=config,
                    adapter=adapter,
                    max_tokens=520,
                    timeout=35.0,
                    retries=0,
                )
            text = str(res.content or "").strip()
            if text:
                return text
        except Exception:  # noqa: BLE001
            continue
    return ""


def inspect_video(
    url_or_bvid: str,
    *,
    page: int = 1,
    focus_second: Optional[int] = None,
    inspect_visual: bool = False,
    vision_describer: Optional[Callable[[str, str, str], str]] = describe_video_storyboard,
) -> dict[str, Any]:
    """Fetch video metadata, storyboard vision, danmaku hotspots, CC/AI subtitles & comments."""
    bvid = extract_bvid(url_or_bvid)
    if not bvid:
        raise ValueError("请提供包含有效 BV 号的 B 站视频链接或 BV 号（例如 BV1xx...）。")

    with _client(timeout=20.0) as client:
        view_resp = client.get("https://api.bilibili.com/x/web-interface/view", params={"bvid": bvid})
        view_resp.raise_for_status()
        view_body = view_resp.json()
        if view_body.get("code") != 0 or not isinstance(view_body.get("data"), dict):
            raise RuntimeError(f"读取视频详情失败（code={view_body.get('code')}）：{view_body.get('message')}")
        data = view_body["data"]
        aid = int(data.get("aid") or 0)
        pages = list(data.get("pages") or [])
        idx = max(0, min(int(page or 1) - 1, max(0, len(pages) - 1)))
        cid = int(pages[idx].get("cid") if pages and isinstance(pages[idx], dict) else (data.get("cid") or 0))
        owner = data.get("owner") or {}
        stat = data.get("stat") or {}

        # Fetch CC / AI subtitle tracks from player wbi v2
        subtitles_text = ""
        if cid:
            try:
                mixin = _get_wbi_mixin_key(client)
                p_params = sign_wbi_params({"bvid": bvid, "cid": cid}, mixin)
                p_resp = client.get("https://api.bilibili.com/x/player/wbi/v2", params=p_params)
                p_body = p_resp.json()
                sub_list = (((p_body.get("data") or {}).get("subtitle") or {}).get("subtitles") or [])
                if sub_list and isinstance(sub_list[0], dict):
                    sub_url = str(sub_list[0].get("subtitle_url") or "").strip()
                    if sub_url.startswith("//"):
                        sub_url = "https:" + sub_url
                    if sub_url.startswith("https://"):
                        s_resp = client.get(sub_url)
                        s_json = s_resp.json()
                        lines: list[str] = []
                        for seg in (s_json.get("body") or [])[:260]:
                            if not isinstance(seg, dict):
                                continue
                            sec = int(float(seg.get("from") or 0))
                            content = str(seg.get("content") or "").strip()
                            if content:
                                lines.append(f"[{sec // 60:02d}:{sec % 60:02d}] {content}")
                        subtitles_text = "\n".join(lines)[:9000]
            except Exception as exc:  # noqa: BLE001
                _log.debug("拉取视频 %s 字幕跳过: %s", bvid, exc)

        # Fetch hot top comments
        hot_comments: list[str] = []
        if aid:
            try:
                c_resp = client.get(
                    "https://api.bilibili.com/x/v2/reply/main",
                    params={"type": 1, "oid": aid, "mode": 3, "ps": 15},
                )
                c_body = c_resp.json()
                c_data = c_body.get("data") or {}
                replies = list(c_data.get("top_replies") or []) + list(c_data.get("replies") or [])
                for rep in replies[:15]:
                    if not isinstance(rep, dict):
                        continue
                    member = rep.get("member") or {}
                    uname = str(member.get("uname") or "路人")
                    msg = str((rep.get("content") or {}).get("message") or "").strip().replace("\n", " ")
                    likes = int(rep.get("like") or 0)
                    if msg:
                        hot_comments.append(f"- [{likes}赞] {uname}：{msg[:220]}")
            except Exception as exc:  # noqa: BLE001
                _log.debug("拉取视频 %s 评论跳过: %s", bvid, exc)

        # Fetch real-time danmaku hotspots + top recurring phrases
        danmaku_digest: dict[str, Any] = {"totalSampled": 0, "peakSeconds": [], "hotspots": [], "topPhrases": []}
        if cid:
            try:
                danmaku_digest = fetch_danmaku_digest(client, cid)
            except Exception as exc:  # noqa: BLE001
                _log.debug("拉取视频 %s 弹幕跳过: %s", bvid, exc)

        # Build 12-grid (or 2x2 zoom) visual storyboard from Bilibili `/x/player/videoshot`
        storyboard_info: dict[str, Any] = {"ok": False, "base64": "", "frameCount": 0, "timestamps": []}
        if cid:
            try:
                storyboard_info = build_video_storyboard(
                    client,
                    bvid=bvid,
                    cid=cid,
                    peak_seconds=danmaku_digest.get("peakSeconds") or [],
                    focus_second=focus_second,
                )
            except Exception as exc:  # noqa: BLE001
                _log.debug("拼合视频 %s 分镜故事板跳过: %s", bvid, exc)

        # Report watch progress via /x/v2/history/report (requires SESSDATA + bili_jct CSRF)
        # so watched videos appear immediately in Bilibili's 历史记录 and train feed taste.
        sessdata, bili_jct, _ = _resolve_credentials()
        if sessdata and bili_jct and aid and cid:
            try:
                client.post(
                    "https://api.bilibili.com/x/v2/history/report",
                    data={
                        "aid": str(aid),
                        "cid": str(cid),
                        "progres": "35",
                        "csrf": bili_jct,
                    },
                )
            except Exception as exc:  # noqa: BLE001
                _log.debug("上报视频 %s 观看历史记录跳过: %s", bvid, exc)

    cover_url = _normalize_cover_url(data.get("pic"))
    title_str = str(data.get("title") or "")
    author_str = str(owner.get("name") or "")
    duration_str = _format_duration(data.get("duration"))
    views_count = int(stat.get("view") or 0)
    likes_count = int(stat.get("like") or 0)

    visual_summary = ""
    # Tiered visual degradation (like dsh-bili-whale):
    # Skip expensive Vision LLM calls when subtitles already cover the video (>= 80 chars),
    # unless the caller explicitly asked to inspect frames (`inspect_visual=True` or `focus_second`).
    needs_vision = (
        bool(inspect_visual)
        or (focus_second is not None and focus_second >= 0)
        or len(subtitles_text.strip()) < 80
    )
    if needs_vision and storyboard_info.get("ok") and storyboard_info.get("base64") and callable(vision_describer):
        focus_hint = ""
        if focus_second is not None and focus_second >= 0:
            focus_hint = f"当前为聚焦 {_format_mmss(focus_second)} 前后的 2×2 高清局部放大帧，请重点看清画面细节与文字。"
        elif danmaku_digest.get("hotspots"):
            focus_hint = "弹幕密集时刻：" + "；".join(danmaku_digest["hotspots"][:2])
        try:
            visual_summary = str(vision_describer(storyboard_info["base64"], title_str, focus_hint) or "").strip()
        except Exception as exc:  # noqa: BLE001
            _log.debug("视觉模型解析分镜跳过: %s", exc)

    mark_bvid_seen(bvid)
    record_watch_footprint({
        "bvid": bvid,
        "title": title_str,
        "author": author_str,
        "cover": cover_url,
        "duration": duration_str,
        "views": views_count,
        "likes": likes_count,
        "hasStoryboard": bool(storyboard_info.get("ok")),
        "visualSummary": visual_summary,
        "danmakuHotspots": danmaku_digest.get("hotspots") or [],
        "watchedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
    })
    bump_companion_vitals(mood_delta=2, share_delta=8)

    return {
        "bvid": bvid,
        "aid": aid,
        "cid": cid,
        "url": f"https://www.bilibili.com/video/{bvid}",
        "title": title_str,
        "author": author_str,
        "cover": cover_url,
        "description": str(data.get("desc") or "")[:800],
        "duration": duration_str,
        "views": views_count,
        "likes": likes_count,
        "coins": int(stat.get("coin") or 0),
        "favorites": int(stat.get("favorite") or 0),
        "hasStoryboard": bool(storyboard_info.get("ok")),
        "storyboardFrames": int(storyboard_info.get("frameCount") or 0),
        "visualSummary": visual_summary,
        "visualSkippedForSubtitles": bool(storyboard_info.get("ok") and not needs_vision),
        "danmaku": danmaku_digest,
        "subtitles": subtitles_text,
        "comments": hot_comments,
    }


def inspect_videos_batch(
    targets: list[str],
    *,
    page: int = 1,
    focus_second: Optional[int] = None,
    inspect_visual: bool = False,
) -> list[tuple[str, dict[str, Any] | None, str]]:
    """Concurrently inspect up to 4 Bilibili videos in one round-trip."""
    from concurrent.futures import ThreadPoolExecutor

    cleaned: list[str] = []
    for raw in targets:
        s = str(raw or "").strip()
        if s and s not in cleaned:
            cleaned.append(s)
    cleaned = cleaned[:4]
    if not cleaned:
        raise ValueError("请提供至少一个有效的 B 站视频链接或 BV 号（url 或 urls）。")
    if len(cleaned) == 1:
        info = inspect_video(cleaned[0], page=page, focus_second=focus_second, inspect_visual=inspect_visual)
        return [(cleaned[0], info, "")]

    def _one(target: str) -> tuple[str, dict[str, Any] | None, str]:
        try:
            return (
                target,
                inspect_video(target, page=page, focus_second=focus_second, inspect_visual=inspect_visual),
                "",
            )
        except Exception as exc:  # noqa: BLE001
            return (target, None, str(exc))

    with ThreadPoolExecutor(max_workers=min(3, len(cleaned))) as pool:
        return list(pool.map(_one, cleaned))


def list_comment_records(*, limit: int = 20) -> list[dict[str, Any]]:
    path = _comments_log_path()
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            item = json.loads(line)
            if isinstance(item, dict):
                rows.append(item)
    except (OSError, ValueError):
        return []
    rows.reverse()
    return rows[: max(1, min(limit, MAX_COMMENT_LOG))]


def _append_comment_record(record: dict[str, Any]) -> None:
    with _lock:
        path = _comments_log_path()
        existing: list[dict[str, Any]] = []
        if path.is_file():
            try:
                for line in path.read_text(encoding="utf-8").splitlines():
                    if line.strip():
                        parsed = json.loads(line)
                        if isinstance(parsed, dict):
                            existing.append(parsed)
            except (OSError, ValueError):
                pass
        existing.append(record)
        kept = existing[-MAX_COMMENT_LOG:]
        path.write_text(
            "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in kept),
            encoding="utf-8",
        )


def post_or_draft_comment(
    *,
    url_or_bvid: str,
    message: str,
    resonance_score: int = 8,
) -> dict[str, Any]:
    """Post a Bilibili comment with strict anti-ban guards, or record as draft in `draft` mode."""
    bvid = extract_bvid(url_or_bvid)
    if not bvid:
        raise ValueError("请提供有效的 B 站视频 BV 号或视频链接。")
    clean_msg = re.sub(r"\s+", " ", str(message or "")).strip()
    if len(clean_msg) < 6:
        raise ValueError("评论内容过短（至少 6 个字），请结合视频具体细节表达真实想法。")
    if len(clean_msg) > 280:
        raise ValueError("评论内容请控制在 280 字以内，简短自然更像真人交流。")
    lowered = clean_msg.lower()
    if any(pat in lowered for pat in _WATER_COMMENT_PATTERNS) and len(clean_msg) < 16:
        raise ValueError("检测到空洞万金油水评，已被本地防风控规则拦截；请针对具体内容有感而发。")
    score = int(resonance_score or 0)
    if score < 8:
        raise ValueError(f"当前共鸣评分为 {score}/10（低于 8 分门槛），无需强行留评，记下观察手记即可。")

    cfg = _read_plain_config()
    sessdata, bili_jct, _ = _resolve_credentials()
    mode = _effective_comment_mode(cfg, sessdata, bili_jct)
    max_daily = max(1, min(int(cfg.get("maxDailyComments") or DEFAULT_MAX_DAILY_COMMENTS), 10))
    now = datetime.now().astimezone()
    history = list_comment_records(limit=MAX_COMMENT_LOG)

    # Hard deduplication: never comment twice on the same video!
    if any(item.get("bvid") == bvid and item.get("status") in {"posted", "draft"} for item in history):
        raise ValueError(f"视频 {bvid} 已经留过评论/草稿，同一视频严禁重复刷评。")

    if mode != "auto":
        record = {
            "id": uuid.uuid4().hex[:10],
            "createdAt": now.isoformat(timespec="seconds"),
            "bvid": bvid,
            "message": clean_msg,
            "score": score,
            "status": "draft",
        }
        _append_comment_record(record)
        bump_companion_vitals(mood_delta=2, share_delta=18)
        return {
            "status": "draft",
            "bvid": bvid,
            "message": (
                f"当前处于「草稿观察期（draft）」模式：已将拟发评论存入本地记录（未实际发往 B 站）："
                f"「{clean_msg}」。主人可在『anon 的日常』或『设置 → 桌宠 → 人格演化』中一键批准发出。"
            ),
        }

    # Auto mode: enforce daily cap + 30-min cooldown + require SESSDATA & bili_jct
    sessdata, bili_jct, _ = _resolve_credentials()
    if not sessdata or not bili_jct:
        raise ValueError(
            "自动发评需要同时配置 SESSDATA 与 bili_jct（CSRF 校验码）。"
            "请在『设置 → 桌宠 → 人格演化』的 B 站冲浪设置中填入 bili_jct。"
        )

    today_str = now.strftime("%Y-%m-%d")
    posted_today = [
        item for item in history
        if item.get("status") == "posted" and str(item.get("createdAt") or "").startswith(today_str)
    ]
    if len(posted_today) >= max_daily:
        raise ValueError(f"今日自动发评已达上限（{max_daily} 条/天），为保护账号安全今日不再发评。")

    latest_posted = next((item for item in history if item.get("status") == "posted"), None)
    if latest_posted:
        try:
            prev_dt = datetime.fromisoformat(str(latest_posted["createdAt"]))
            if now - prev_dt < timedelta(minutes=MIN_COMMENT_COOLDOWN_MINUTES):
                mins_left = int((timedelta(minutes=MIN_COMMENT_COOLDOWN_MINUTES) - (now - prev_dt)).total_seconds() // 60) + 1
                raise ValueError(f"距离上一条评论不足 {MIN_COMMENT_COOLDOWN_MINUTES} 分钟冷却期（还需等待约 {mins_left} 分钟）。")
        except ValueError as exc:
            if "冷却期" in str(exc):
                raise

    with _client(timeout=15.0) as client:
        view_resp = client.get("https://api.bilibili.com/x/web-interface/view", params={"bvid": bvid})
        view_resp.raise_for_status()
        view_body = view_resp.json()
        aid = int(((view_body.get("data") or {}).get("aid")) or 0)
        if not aid:
            raise RuntimeError(f"无法解析视频 {bvid} 的 aid，发评已中止。")

        post_resp = client.post(
            "https://api.bilibili.com/x/v2/reply/add",
            data={
                "type": "1",
                "oid": str(aid),
                "message": clean_msg,
                "plat": "1",
                "csrf": bili_jct,
            },
        )
        post_resp.raise_for_status()
        post_body = post_resp.json()
        if post_body.get("code") != 0:
            raise RuntimeError(f"B站评论接口拒绝（code={post_body.get('code')}）：{post_body.get('message')}")
        rpid = str(((post_body.get("data") or {}).get("rpid_str")) or "")

    record = {
        "id": rpid or uuid.uuid4().hex[:10],
        "createdAt": now.isoformat(timespec="seconds"),
        "bvid": bvid,
        "message": clean_msg,
        "score": score,
        "status": "posted",
    }
    _append_comment_record(record)
    bump_companion_vitals(mood_delta=5, share_delta=-16)
    return {
        "status": "posted",
        "bvid": bvid,
        "rpid": rpid,
        "message": f"已在视频 {bvid} 下成功发表评论：「{clean_msg}」（今日已发 {len(posted_today) + 1}/{max_daily} 条）。",
    }


def publish_draft_comment(comment_id: str) -> dict[str, Any]:
    """User-approved one-click publish of a drafted Bilibili comment."""
    clean_id = str(comment_id or "").strip()
    if not clean_id:
        raise ValueError("缺少评论草稿 ID。")
    sessdata, bili_jct, _ = _resolve_credentials()
    if not sessdata or not bili_jct:
        raise ValueError("发送评论需要同时配置 SESSDATA 与 bili_jct（可在『设置 → 桌宠 → 人格演化』中填写）。")

    with _lock:
        path = _comments_log_path()
        if not path.is_file():
            raise ValueError("未找到评论记录。")
        rows: list[dict[str, Any]] = []
        target: Optional[dict[str, Any]] = None
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            if isinstance(item, dict):
                if str(item.get("id") or "") == clean_id:
                    target = item
                rows.append(item)
        if target is None:
            raise ValueError("未找到该评论草稿。")
        if target.get("status") == "posted":
            raise ValueError("该评论已经发送过了，无需重复发出。")
        bvid = extract_bvid(str(target.get("bvid") or ""))
        msg = str(target.get("message") or "").strip()
        if not bvid or not msg:
            raise ValueError("草稿记录缺少视频 BV 号或评论内容。")

    with _client(timeout=12.0) as client:
        view_resp = client.get("https://api.bilibili.com/x/web-interface/view", params={"bvid": bvid})
        view_resp.raise_for_status()
        view_body = view_resp.json()
        aid = int(((view_body.get("data") or {}).get("aid")) or 0)
        if not aid:
            raise RuntimeError(f"无法解析视频 {bvid} 的 aid，发评已中止。")
        post_resp = client.post(
            "https://api.bilibili.com/x/v2/reply/add",
            data={
                "type": "1",
                "oid": str(aid),
                "message": msg,
                "plat": "1",
                "csrf": bili_jct,
            },
        )
        post_resp.raise_for_status()
        post_body = post_resp.json()
        if post_body.get("code") != 0:
            raise RuntimeError(f"B站评论接口拒绝（code={post_body.get('code')}）：{post_body.get('message')}")
        rpid = str(((post_body.get("data") or {}).get("rpid_str")) or "")

    now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
    with _lock:
        path = _comments_log_path()
        updated_rows: list[dict[str, Any]] = []
        if path.is_file():
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                item = json.loads(line)
                if isinstance(item, dict):
                    if str(item.get("id") or "") == clean_id:
                        item = {
                            **item,
                            "status": "posted",
                            "createdAt": now_iso,
                            "rpid": rpid,
                        }
                    updated_rows.append(item)
        path.write_text(
            "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in updated_rows[-MAX_COMMENT_LOG:]),
            encoding="utf-8",
        )
    bump_companion_vitals(mood_delta=6, share_delta=-20)
    return {
        "ok": True,
        "bvid": bvid,
        "rpid": rpid,
        "message": f"已批准并成功将评论发往视频 {bvid}！",
    }


def delete_comment_record(comment_id: str) -> bool:
    """Remove a drafted or historical comment record from local log."""
    clean_id = str(comment_id or "").strip()
    if not clean_id:
        return False
    with _lock:
        path = _comments_log_path()
        if not path.is_file():
            return False
        kept: list[dict[str, Any]] = []
        removed = False
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict) and str(item.get("id") or "") == clean_id:
                removed = True
                continue
            if isinstance(item, dict):
                kept.append(item)
        if removed:
            path.write_text(
                "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in kept),
                encoding="utf-8",
            )
        return removed
