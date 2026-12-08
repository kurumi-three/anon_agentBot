"""热门项目精读：每天挑一个最值得读的新项目，读完写成学习笔记进知识库。

和 github_trending 的分工：
  * github_trending —— 广度，报「有哪些新项目」（列表 + 通知）
  * github_study    —— 深度，挑一个「值得读的」精读（README + 结构 → 笔记）

精读素材全走 GitHub API（免 token 可用）：
  README（正文最长的一手材料）、语言构成（技术选型）、顶层目录（架构轮廓）。

笔记视角是**对 personAi 的启发**——不是写技术书摘，而是回答「这个项目有什么
我能借鉴到自己桌宠项目里」。笔记落 `knowledge/learned/`，之后聊到相关话题
knowledge_loader 会自动注入，等于真的「学会了」。
"""
from __future__ import annotations

import base64
import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from personai.config import atomic_write_json, get_personai_dir
from personai.common.log import get_logger

_log = get_logger("github_study")

_API_ROOT = "https://api.github.com"

# README 截多长喂模型：1.5 万字符够覆盖绝大多数项目的说明部分
_README_CLIP = 15_000
# 目录树只看顶层 + 一层子目录，深了没意义还费 token
_TREE_LIMIT = 60
# 已精读过的项目记这么多条
_SEEN_LIMIT = 200

_lock = threading.RLock()


def _seen_path() -> Path:
    return get_personai_dir() / "github-study-seen.json"


def load_studied(path: Optional[Path] = None) -> list[str]:
    p = path or _seen_path()
    try:
        data = json.loads(p.read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return []
    repos = data.get("repos") if isinstance(data, dict) else None
    return [str(x) for x in repos if str(x)] if isinstance(repos, list) else []


def save_studied(repos: list[str], path: Optional[Path] = None) -> None:
    with _lock:
        atomic_write_json(path or _seen_path(), {"repos": repos[-_SEEN_LIMIT:]})


# ── 选题 ──

# 明显不适合"精读学架构"的项目：清单/教程/面经/awesome 这类没有代码可读
_LOW_VALUE_MARKERS = (
    "awesome",
    "roadmap",
    "interview",
    "cheatsheet",
    "checklist",
    "tutorial",
    "book",
    "notes",
    "collection",
    "resources",
    "papers",
    "leetcode",
)


def score_candidate(repo: dict[str, Any]) -> float:
    """给候选项目打分，挑「最值得精读」的那个。

    偏好：有描述、有明确语言、星数高但不必最高（清单类项目常年最高星，
    却没什么可读的代码）。命中低价值关键词的重罚。
    """
    name = str(repo.get("fullName") or "").lower()
    desc = str(repo.get("description") or "")
    language = str(repo.get("language") or "")
    stars = int(repo.get("stars") or 0)

    score = 0.0
    # 星数取对数式的温和加权：1k 和 10k 的差距不该压倒其它信号
    score += min(stars, 20_000) / 4_000
    if language:
        score += 2.0  # 有主语言 = 有代码可读
    if desc:
        score += 1.5
    if len(desc) > 40:
        score += 0.5  # 说得清自己干什么
    haystack = f"{name} {desc.lower()}"
    if any(marker in haystack for marker in _LOW_VALUE_MARKERS):
        score -= 6.0  # 清单/教程类：星虽高但没架构可学
    return score


def pick_target(
    repos: list[dict[str, Any]], studied: list[str]
) -> Optional[dict[str, Any]]:
    """从候选里挑一个没读过、最值得读的。"""
    known = set(studied)
    fresh = [
        repo
        for repo in repos
        if str(repo.get("fullName") or "") and str(repo.get("fullName")) not in known
    ]
    if not fresh:
        return None
    return max(fresh, key=score_candidate)


# ── 取素材 ──


def _headers() -> dict[str, str]:
    from personai.learning.github_trending import _headers as trending_headers

    return trending_headers()


def fetch_readme(full_name: str, *, timeout: float = 30.0) -> str:
    """取 README 正文（base64 解码）。取不到返回空串。"""
    import httpx

    try:
        response = httpx.get(
            f"{_API_ROOT}/repos/{full_name}/readme",
            headers=_headers(),
            timeout=timeout,
        )
        if response.status_code != 200:
            return ""
        payload = response.json()
        raw = str(payload.get("content") or "")
        if str(payload.get("encoding")) != "base64" or not raw:
            return ""
        return base64.b64decode(raw).decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        _log.warning("取 %s 的 README 失败: %s", full_name, exc)
        return ""


def fetch_languages(full_name: str, *, timeout: float = 30.0) -> dict[str, int]:
    import httpx

    try:
        response = httpx.get(
            f"{_API_ROOT}/repos/{full_name}/languages",
            headers=_headers(),
            timeout=timeout,
        )
        if response.status_code != 200:
            return {}
        payload = response.json()
        return {str(k): int(v) for k, v in payload.items()} if isinstance(payload, dict) else {}
    except Exception as exc:  # noqa: BLE001
        _log.warning("取 %s 的语言构成失败: %s", full_name, exc)
        return {}


def fetch_tree(
    full_name: str, default_branch: str = "", *, timeout: float = 30.0
) -> list[str]:
    """取顶层结构（目录 + 顶层文件），用来看架构轮廓。"""
    import httpx

    branch = str(default_branch or "").strip() or "HEAD"
    try:
        response = httpx.get(
            f"{_API_ROOT}/repos/{full_name}/git/trees/{branch}",
            headers=_headers(),
            timeout=timeout,
        )
        if response.status_code != 200:
            return []
        tree = response.json().get("tree")
        if not isinstance(tree, list):
            return []
        entries: list[str] = []
        for item in tree:
            if not isinstance(item, dict):
                continue
            path = str(item.get("path") or "")
            if not path:
                continue
            suffix = "/" if str(item.get("type")) == "tree" else ""
            entries.append(path + suffix)
        return entries[:_TREE_LIMIT]
    except Exception as exc:  # noqa: BLE001
        _log.warning("取 %s 的目录树失败: %s", full_name, exc)
        return []


def format_languages(languages: dict[str, int]) -> str:
    """语言构成 → "Rust 74% · Python 15%"。"""
    total = sum(languages.values())
    if total <= 0:
        return ""
    ranked = sorted(languages.items(), key=lambda kv: kv[1], reverse=True)[:4]
    return " · ".join(f"{name} {value * 100 // total}%" for name, value in ranked)


def build_material(repo: dict[str, Any], *, timeout: float = 30.0) -> dict[str, Any]:
    """把一个项目的精读素材凑齐。"""
    full_name = str(repo.get("fullName") or "")
    readme = fetch_readme(full_name, timeout=timeout)
    languages = fetch_languages(full_name, timeout=timeout)
    tree = fetch_tree(full_name, str(repo.get("defaultBranch") or ""), timeout=timeout)
    return {
        "repo": repo,
        "readme": readme[:_README_CLIP],
        "languages": languages,
        "languageSummary": format_languages(languages),
        "tree": tree,
    }


def render_material(material: dict[str, Any]) -> str:
    """素材 → 喂模型的文本。"""
    repo = material.get("repo") or {}
    lines = [
        f"项目：{repo.get('fullName')}",
        f"星数：{repo.get('stars')}",
        f"简介：{repo.get('description') or '（无）'}",
    ]
    lang_summary = str(material.get("languageSummary") or "")
    if lang_summary:
        lines.append(f"语言构成：{lang_summary}")
    tree = material.get("tree") or []
    if tree:
        lines.append("顶层结构：\n" + "\n".join(f"  {item}" for item in tree))
    readme = str(material.get("readme") or "").strip()
    lines.append("\nREADME：\n" + (readme or "（这个项目没有 README）"))
    return "\n".join(lines)


# ── 精读提示词（视角：对 personAi 的启发）──


def build_study_prompt() -> str:
    return (
        "你是 personAi 桌宠助手项目的开发搭档。personAi 是一个本地优先的桌面 AI 桌宠："
        "Python + PySide6 桌面壳、Live2D 立绘、语音对话（唤醒词/打断/TTS）、"
        "多帮手协作的「桌宠空间」（像素办公室 + 任务卡）、本地知识库与长期记忆、"
        "分能力门控的工具系统（联网/UI 自动化/自学技能/定时任务，默认全关、危险操作要用户确认）。\n\n"
        "现在给你一个 GitHub 上新出的热门项目，请精读后写一份学习笔记。"
        "**重点不是介绍这个项目，而是回答「它有什么能借鉴到 personAi」**。\n\n"
        "按这四节写，用 markdown 二级标题：\n"
        "## 它解决什么问题\n"
        "两三句说清它的定位和目标用户。\n\n"
        "## 怎么做的\n"
        "技术选型与关键实现思路（从语言构成、目录结构、README 里的架构说明推断）。"
        "看不出来的地方直说看不出来，不要编造。\n\n"
        "## 值得学的地方\n"
        "具体到「哪个做法」，不要写「设计优雅」这种空话。也写它的取舍和局限。\n\n"
        "## 对 personAi 的启发\n"
        "这是最重要的一节。列 1 到 3 条**可落地**的借鉴点，每条说明："
        "借鉴什么、能用在 personAi 的哪个部分、大致怎么做。"
        "如果这个项目跟 personAi 确实没什么关系，就诚实地写「没有直接可借鉴的」"
        "并说明原因——不要硬凑联系。\n\n"
        "整篇 600 到 1000 字。不要复述 README 原文，不要贴大段代码，"
        "不要写「总结」「结语」这类收尾段。"
    )


def study_repo(
    repo: dict[str, Any],
    *,
    complete: Callable[..., str],
    timeout: float = 90.0,
    material_timeout: float = 30.0,
) -> tuple[str, str]:
    """精读一个项目。返回 (笔记正文, 错误)。complete 为调用方提供的 ModelService.complete_chat。"""
    full_name = str(repo.get("fullName") or "")
    if not full_name:
        return "", "项目名为空"

    material = build_material(repo, timeout=material_timeout)
    if not str(material.get("readme") or "").strip() and not material.get("tree"):
        return "", f"{full_name} 既没 README 也读不到结构，跳过"

    try:
        from personai.metrics.usage import usage_source

        with usage_source("study"):
            text = complete(
                [
                    {"role": "system", "content": build_study_prompt()},
                    {"role": "user", "content": render_material(material)},
                ],
                timeout=timeout,
            )
    except Exception as exc:  # noqa: BLE001
        return "", f"精读调用失败：{type(exc).__name__}: {exc}"

    note = str(text or "").strip()
    if not note:
        return "", "模型返回空"
    return note, ""


def _learned_notes_root() -> Path:
    from personai.config import get_app_root

    return get_app_root() / "knowledge" / "learned"


def _sanitize_note_name(name: str) -> str:
    """笔记名 → 安全文件名：只留中英文数字连字符，防路径穿越。"""
    import re

    value = str(name or "").strip()
    value = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", value).strip("-_")
    return value[:60]


def save_note(repo: dict[str, Any], note: str) -> Optional[Path]:
    """把 GitHub 项目精读笔记写入本地知识库 knowledge/learned/（不覆盖旧笔记）。"""
    from personai.platform_adapter import files as fsio

    full_name = str(repo.get("fullName") or "unknown")
    stars = repo.get("stars") or 0
    url = str(repo.get("url") or "")
    title = f"精读 {full_name.replace('/', '-')}"
    slug = _sanitize_note_name(title) or "github-study-note"
    header = (
        f"# {title}\n\n"
        f"> 学习时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}"
        + (f" · 来源：{url}" if url else "")
        + "\n"
        f"> GitHub 热门项目精读 · {full_name} · {stars} 星"
        f" · {str(repo.get('language') or '未标语言')}\n\n"
    )
    try:
        return fsio.write_new_text(
            _learned_notes_root(),
            slug,
            ".md",
            header + note.strip() + "\n",
        )
    except Exception as exc:  # noqa: BLE001
        _log.warning("学习笔记落盘失败: %s", exc)
        return None


def _strip_markdown(text: str) -> str:
    """剥掉 markdown 强调符号——念出来不能有「工具星星星星」。"""
    import re

    value = str(text or "")
    value = re.sub(r"\*\*([^*]*)\*\*", r"\1", value)  # **粗体**
    value = re.sub(r"`([^`]*)`", r"\1", value)  # `代码`
    value = value.replace("**", "").replace("`", "").strip()
    return value


def _is_list_head(line: str) -> bool:
    """这行是不是一个要点的开头（编号或项目符号）。"""
    import re

    return bool(re.match(r"^(?:[-*+]|\d+[.、)])\s+", line.strip()))


def extract_takeaways(note: str, *, limit: int = 3) -> list[str]:
    """抽「对 personAi 的启发」那节的要点，用于通知摘要与口播。

    只取每条要点的**标题行**（列表项的第一行）：模型常写成
    「1. **借鉴点**\\n   一段解释…」，续行属于解释不是新要点。
    """
    import re

    lines = str(note or "").splitlines()
    collecting = False
    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("##"):
            collecting = "启发" in stripped
            continue
        if not collecting or not stripped:
            continue
        if not _is_list_head(stripped):
            continue  # 续行/解释段，跳过
        cleaned = _strip_markdown(re.sub(r"^(?:[-*+]|\d+[.、)])\s+", "", stripped))
        cleaned = cleaned.rstrip("：:").strip()
        if len(cleaned) < 6:
            continue
        out.append(cleaned[:120])
        if len(out) >= limit:
            break
    return out


def format_study_notice(repo: dict[str, Any], note: str) -> str:
    """通知正文：项目一句话 + 启发要点。"""
    stars = int(repo.get("stars") or 0)
    star_text = f"{stars / 1000:.1f}k" if stars >= 1000 else str(stars)
    head = (
        f"{repo.get('fullName')}（{star_text} 星 · "
        f"{repo.get('language') or '未标语言'}）\n"
        f"{str(repo.get('description') or '').strip()[:100]}"
    )
    takeaways = extract_takeaways(note)
    if takeaways:
        head += "\n\n可以借鉴：\n" + "\n".join(f"· {item}" for item in takeaways)
    return head


def format_study_speech(repo: dict[str, Any], note: str) -> str:
    """口播版：念项目名 + 第一条启发。"""
    from personai.learning.github_trending import _repo_short_name, spoken_stars

    name = _repo_short_name(str(repo.get("fullName") or ""))
    text = (
        f"今天精读了 GitHub 上一个新项目，叫 {name}，"
        f"{spoken_stars(repo.get('stars') or 0)} 星。"
    )
    takeaways = extract_takeaways(note, limit=1)
    if takeaways:
        text += f"我觉得能借鉴的是：{takeaways[0][:80]} 详细笔记我写进知识库了。"
    else:
        text += "笔记我写进知识库了。"
    return text


def run_daily_study(
    *,
    complete: Callable[..., str],
    days: int = 7,
    min_stars: int = 50,
    language: str = "",
    candidates: int = 8,
    seen_path: Optional[Path] = None,
) -> dict[str, Any]:
    """一次完整的每日精读。返回 {repo, note, path, error}。

    异常一律吞掉写进 error——定时任务里不该抛。
    """
    from personai.learning import github_trending

    try:
        repos = github_trending.fetch_trending(
            days=days, min_stars=min_stars, language=language, limit=candidates
        )
    except Exception as exc:  # noqa: BLE001
        return {"error": f"查热门项目失败：{exc}"}
    if not repos:
        return {"error": "没查到候选项目"}

    studied = load_studied(seen_path)
    target = pick_target(repos, studied)
    if target is None:
        return {"error": "候选项目都精读过了"}

    note, error = study_repo(target, complete=complete)
    if error:
        return {"repo": target, "error": error}

    path = save_note(target, note)
    save_studied(studied + [str(target.get("fullName") or "")], seen_path)
    _log.info(
        "精读完成：%s（笔记 %d 字 → %s）",
        target.get("fullName"),
        len(note),
        path.name if path else "落盘失败",
    )
    return {"repo": target, "note": note, "path": path, "error": ""}
