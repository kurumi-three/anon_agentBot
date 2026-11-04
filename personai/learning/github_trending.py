"""GitHub 热门项目速报：定时查一次「最近新出的高星项目」，桌宠念给你听。

用 GitHub Search API 而不是爬 trending 页面——接口稳定、带结构化字段
（星数/语言/描述），也不会因为页面改版就断。免 token 可用（未认证限流
每分钟 10 次搜索，定时任务这种频率完全够）；配了 token 则自动带上。

去重：记住已经报过的仓库全名，下次只报新出现的——同一个项目不会天天念。
存储：`.personai/github-trending-seen.json`
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from personai.config import atomic_write_json, get_personai_dir
from personai.common.log import get_logger

_log = get_logger("github_trending")

_API_URL = "https://api.github.com/search/repositories"

# 已报过的仓库最多记这么多条，超了丢最早的（防止文件无限长）
_SEEN_LIMIT = 400

# 语言别名 → GitHub 的 language: 限定值
_LANGUAGE_ALIASES = {
    "python": "Python",
    "py": "Python",
    "ts": "TypeScript",
    "typescript": "TypeScript",
    "js": "JavaScript",
    "javascript": "JavaScript",
    "rust": "Rust",
    "go": "Go",
    "golang": "Go",
    "c++": "C++",
    "cpp": "C++",
    "java": "Java",
    "c#": "C#",
    "csharp": "C#",
    "swift": "Swift",
    "kotlin": "Kotlin",
    "lua": "Lua",
    "shell": "Shell",
}

_lock = threading.RLock()


def _seen_path() -> Path:
    return get_personai_dir() / "github-trending-seen.json"


def load_seen(path: Optional[Path] = None) -> list[str]:
    p = path or _seen_path()
    try:
        data = json.loads(p.read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return []
    repos = data.get("repos") if isinstance(data, dict) else None
    return [str(x) for x in repos if str(x)] if isinstance(repos, list) else []


def save_seen(repos: list[str], path: Optional[Path] = None) -> None:
    with _lock:
        atomic_write_json(path or _seen_path(), {"repos": repos[-_SEEN_LIMIT:]})


def normalize_language(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    return _LANGUAGE_ALIASES.get(raw.lower(), raw)


def build_query(
    *,
    days: int = 7,
    min_stars: int = 50,
    language: str = "",
    now: Optional[datetime] = None,
) -> str:
    """拼 GitHub 搜索语法：最近 N 天创建、星数超过阈值、可选语言。"""
    current = now or datetime.now()
    since = (current - timedelta(days=max(1, min(days, 90)))).strftime("%Y-%m-%d")
    parts = [f"created:>{since}", f"stars:>{max(0, min_stars)}"]
    lang = normalize_language(language)
    if lang:
        parts.append(f"language:{lang}")
    return " ".join(parts)


def _headers() -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "personAI-assistant",
    }
    token = str(os.environ.get("GITHUB_TOKEN") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def fetch_trending(
    *,
    days: int = 7,
    min_stars: int = 50,
    language: str = "",
    limit: int = 5,
    timeout: float = 30.0,
) -> list[dict[str, Any]]:
    """查最近的高星新项目。网络/接口异常抛给调用方处理。"""
    import httpx

    params = {
        "q": build_query(days=days, min_stars=min_stars, language=language),
        "sort": "stars",
        "order": "desc",
        "per_page": max(1, min(limit * 3, 50)),  # 多要一些，去重后仍够数
    }
    response = httpx.get(_API_URL, params=params, headers=_headers(), timeout=timeout)
    if response.status_code == 403:
        raise RuntimeError("GitHub 接口限流（未认证每分钟 10 次），稍后再试")
    response.raise_for_status()
    payload = response.json()
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return []
    return [_simplify(item) for item in items if isinstance(item, dict)]


def _simplify(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "fullName": str(item.get("full_name") or ""),
        "url": str(item.get("html_url") or ""),
        "stars": int(item.get("stargazers_count") or 0),
        "language": str(item.get("language") or ""),
        "description": str(item.get("description") or "").strip(),
        "createdAt": str(item.get("created_at") or ""),
    }


def filter_new(
    repos: list[dict[str, Any]], seen: list[str], *, limit: int = 5
) -> list[dict[str, Any]]:
    """滤掉报过的，只留新项目。"""
    known = set(seen)
    out: list[dict[str, Any]] = []
    for repo in repos:
        name = str(repo.get("fullName") or "")
        if not name or name in known:
            continue
        out.append(repo)
        known.add(name)
        if len(out) >= max(1, limit):
            break
    return out


def format_digest(repos: list[dict[str, Any]], *, days: int = 7) -> str:
    """给桌宠念/写通知用的纯文本速报。"""
    if not repos:
        return ""
    lines = [f"最近 {days} 天 GitHub 上新冒出来的热门项目："]
    for idx, repo in enumerate(repos, start=1):
        stars = repo.get("stars") or 0
        star_text = f"{stars / 1000:.1f}k" if stars >= 1000 else str(stars)
        lang = repo.get("language") or "未标语言"
        desc = str(repo.get("description") or "").strip() or "（没写简介）"
        lines.append(
            f"{idx}. {repo.get('fullName')}（{star_text} 星 · {lang}）\n   {desc[:120]}"
        )
    return "\n".join(lines)


def spoken_stars(stars: int) -> str:
    """星数 → 念得顺口的说法（TTS 用，不要「11 千多星」这种）。"""
    count = max(0, int(stars or 0))
    if count >= 10_000:
        return f"{count // 10_000} 万多"
    if count >= 1_000:
        return f"{count / 1000:.1f} 千".replace(".0 千", " 千多")
    return str(count)


def _repo_short_name(full_name: str) -> str:
    """念名字只念仓库名，不念 owner/——「firecrawl 斜杠 anydoc」很难听。"""
    return str(full_name or "").split("/")[-1] or str(full_name or "")


def format_speech(repos: list[dict[str, Any]]) -> str:
    """桌宠口头播报版：只说第一个，口语化，不念 URL 和 owner。"""
    if not repos:
        return ""
    head = repos[0]
    text = (
        f"GitHub 上最近冒出来个挺火的项目，叫 {_repo_short_name(head.get('fullName', ''))}，"
        f"已经 {spoken_stars(head.get('stars') or 0)} 星了。"
    )
    desc = str(head.get("description") or "").strip()
    if desc:
        text += f"{desc[:60]} "
    if len(repos) > 1:
        text += f"一共 {len(repos)} 个新项目，详情我写在通知里了。"
    return text.strip()


def collect_digest(
    *,
    days: int = 7,
    min_stars: int = 50,
    language: str = "",
    limit: int = 5,
    dedupe: bool = True,
    seen_path: Optional[Path] = None,
) -> tuple[list[dict[str, Any]], str]:
    """查 + 去重 + 记账 + 排版。返回 (新项目列表, 速报文本)。

    异常一律吞掉返回空——定时任务里网络抖动不该刷错误。
    """
    try:
        repos = fetch_trending(
            days=days, min_stars=min_stars, language=language, limit=limit
        )
    except Exception as exc:  # noqa: BLE001
        _log.warning("查 GitHub 热门失败: %s", exc)
        return [], ""

    if dedupe:
        seen = load_seen(seen_path)
        fresh = filter_new(repos, seen, limit=limit)
        if fresh:
            save_seen(
                seen + [str(r.get("fullName") or "") for r in fresh], seen_path
            )
    else:
        fresh = repos[:limit]

    if not fresh:
        _log.info("GitHub 热门没有新项目（都报过了）")
        return [], ""
    return fresh, format_digest(fresh, days=days)
