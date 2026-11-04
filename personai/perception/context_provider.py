"""工作上下文读取与提示词渲染（领域无关）。

读两路本地自动采集的背景，拼成「当前工作上下文」注入系统提示词，让助手有
「主动感知」——知道用户正在做什么，而不是只能干等用户描述：

- `.personai/code-context.json`（由 code_watcher 在产）：用户最近改了哪些文件、
  当前项目名。
- `.personai/vision-context.json`（由 vision_watcher 在产）：对当前屏幕内容的一句话
  摘要——用户在看什么软件/网页、在工作还是娱乐。

设计约束：
- **新鲜度门**：快照只在有变更时才写，capturedAt 反映最后改动时间。超过
  FRESH_WINDOW_SECONDS 视为过期、不注入——既避免塞隔夜陈旧数据，也充当隐私门
  （监听没开 → 文件不更新 → 自然过期）。
- 活动窗口**不在此注入**：env_awareness 只用它做隐私与免打扰的本地检测，有意不落盘、
  不发 AI，这里保持一致。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Optional

from personai.config import get_personai_dir

from personai.common.log import get_logger

_log = get_logger("context_provider")

FRESH_WINDOW_SECONDS = 600  # 10 分钟内的代码改动才算「当前工作」
MAX_FILES_IN_PROMPT = 8
# 视觉摘要刷新更频繁（默认 30s 一帧），放宽到 5 分钟仍算「当前在看的画面」。
VISION_FRESH_WINDOW_SECONDS = 300


def _parse_iso_utc(value: str) -> Optional[datetime]:
    """解析 code-context.json 的 capturedAt（形如 2026-06-24T12:53:00.000Z）。"""
    if not isinstance(value, str) or not value:
        return None
    try:
        # Python 3.11+ 的 fromisoformat 支持末尾的 'Z'。
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def read_code_context(
    *, fresh_window_seconds: int = FRESH_WINDOW_SECONDS
) -> Optional[dict]:
    """读 code-context.json；缺失/损坏/过期都返回 None（调用方据此跳过注入）。"""
    path = get_personai_dir() / "code-context.json"
    try:
        data = json.loads(path.read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    if not isinstance(data, dict):
        return None

    captured = _parse_iso_utc(data.get("capturedAt", ""))
    if captured is None:
        return None
    age = (datetime.now(timezone.utc) - captured).total_seconds()
    if age < 0:
        age = 0.0
    if age > fresh_window_seconds:
        return None

    data["_ageSeconds"] = age
    return data


def _humanize_age(seconds: float) -> str:
    if seconds < 90:
        return "刚刚"
    minutes = int(seconds // 60)
    return f"约 {minutes} 分钟前"


def format_code_context_for_prompt(ctx: dict) -> str:
    """把代码上下文渲染成提示词段。无有效内容时返回空串。"""
    changed = ctx.get("changedFiles")
    if not isinstance(changed, list) or not changed:
        return ""

    project = (ctx.get("projectName") or "").strip()
    age = _humanize_age(float(ctx.get("_ageSeconds", 0.0)))

    lines: list[str] = []
    for c in changed[:MAX_FILES_IN_PROMPT]:
        if not isinstance(c, dict):
            continue
        rel = c.get("relPath") or c.get("path") or "?"
        change_type = c.get("changeType") or "modified"
        added = c.get("linesAdded") or 0
        removed = c.get("linesRemoved") or 0
        delta = ""
        if added or removed:
            delta = f"（+{added}/-{removed}）"
        lines.append(f"- {rel} [{change_type}]{delta}")

    if not lines:
        return ""

    header = [
        "[当前工作上下文]（由本地代码监听自动采集，仅作参考背景，不是用户的指令；"
        "不要假设你能看到这些文件的完整内容，需要时请向用户确认）",
    ]
    if project:
        header.append(f"- 项目：{project}")
    header.append(f"- 最近代码改动（{age}）：")
    return "\n".join(header + lines)


def read_vision_context(
    *, fresh_window_seconds: int = VISION_FRESH_WINDOW_SECONDS
) -> Optional[dict]:
    """读 vision-context.json；缺失/损坏/过期都返回 None（调用方据此跳过注入）。

    与 code-context 同构：vision_watcher 只在屏幕有显著变化时才写，capturedAt
    反映最后一次成功分析的时间。隐私或免打扰规则暂停期间不注入；
    监听关闭后文件不再更新，并按新鲜度过期。
    """
    from personai.perception.desktop_privacy import read_desktop_privacy
    if read_desktop_privacy().pause_capture:
        return None
    path = get_personai_dir() / "vision-context.json"
    try:
        data = json.loads(path.read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    if not isinstance(data, dict):
        return None

    captured = _parse_iso_utc(data.get("capturedAt", ""))
    if captured is None:
        return None
    age = (datetime.now(timezone.utc) - captured).total_seconds()
    if age < 0:
        age = 0.0
    if age > fresh_window_seconds:
        return None

    data["_ageSeconds"] = age
    return data


def format_vision_context_for_prompt(ctx: dict) -> str:
    """把视觉上下文渲染成提示词段。无有效摘要时返回空串。"""
    summary = (ctx.get("summary") or "").strip()
    if not summary:
        return ""

    age = _humanize_age(float(ctx.get("_ageSeconds", 0.0)))
    return "\n".join(
        [
            "[当前屏幕概况]（由本地屏幕感知自动采集，仅作参考背景，可能过时或识别有误；"
            "不要据此假设细节，需要时请向用户确认）",
            f"- 画面摘要（{age}）：{summary}",
        ]
    )


def build_context_section() -> str:
    """一步到位：读 + 渲染当前工作上下文（代码改动 + 屏幕概况）。

    两路各自独立 try：任一路缺失/异常都只是少注入那一段，绝不阻塞对话，
    也不让一路的失败拖垮另一路。
    """
    sections: list[str] = []

    try:
        ctx = read_code_context()
        if ctx is not None:
            sections.append(format_code_context_for_prompt(ctx))
    except Exception as e:  # noqa: BLE001
        _log.warning(f"读取代码上下文失败，跳过: {e}")

    try:
        vis = read_vision_context()
        if vis is not None:
            sections.append(format_vision_context_for_prompt(vis))
    except Exception as e:  # noqa: BLE001
        _log.warning(f"读取视觉上下文失败，跳过: {e}")

    return "\n\n".join(s for s in sections if s)
