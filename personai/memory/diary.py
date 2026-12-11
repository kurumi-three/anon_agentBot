"""桌宠日记（借鉴 HanaAgent diary-writer）：每天回顾一次，存成 markdown。

两个关键设计照搬过来：

* **逻辑日**：凌晨 4 点才算换天。熬夜到 2 点写的东西属于"前一天"，
  符合真人作息——否则跨零点的一晚会被劈成两篇日记。
* **PII 清洗**：素材先脱敏再交给模型。日记的素材来自真实对话痕迹，
  里头可能有邮箱、手机号、密钥、绝对路径，不该原样送出去。

素材只用本地已有的结构化痕迹（会话标题、任务、决策卡、成长反思），
不翻聊天正文——正文里私密内容太多，摘要级素材足够写出有温度的日记。

存储：`.personai/diary/YYYY-MM-DD.md`
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from personai.memory.diary_store import DIARY_DIR_NAME as DIARY_DIR_NAME
from personai.memory.diary_store import diary_dir as _diary_dir
from personai.memory.diary_store import list_diaries as list_diaries
from personai.common.log import get_logger
from personai.metrics.reporting_time import LOGICAL_DAY_CUTOFF_HOUR

_log = get_logger("diary")


# 素材条数上限：日记要有取舍，不是台账
_MAX_TASKS = 12
_MAX_CARDS = 6
_MAX_SESSIONS = 12
_MATERIAL_CLIP = 4_000

# PII 清洗规则（顺序有意：先长后短，避免部分替换留残片）
_PII_PATTERNS: tuple[tuple[str, str], ...] = (
    # 密钥/令牌类先清，别让 sk-xxx 被当成普通单词留下
    (r"\b(?:sk|pk|ghp|gho|github_pat|xoxb|xoxp)[-_][A-Za-z0-9_\-]{8,}", "[密钥]"),
    (r"\b[A-Fa-f0-9]{32,}\b", "[哈希]"),
    (r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b", "[邮箱]"),
    (r"\b1[3-9]\d{9}\b", "[手机号]"),
    (r"\b\d{15,19}\b", "[长数字]"),  # 银行卡/身份证一类
    (r"\b(?:\d{1,3}\.){3}\d{1,3}\b", "[IP]"),
    # Windows 绝对路径 → 只留文件名，避免暴露用户名与目录结构
    (r"[A-Za-z]:\\(?:[^\\\s\"']+\\)*([^\\\s\"']*)", r"…\\\1"),
    (r"/(?:Users|home)/[^/\s\"']+", "/…"),
)


def scrub_pii(text: str) -> str:
    """把素材里的隐私片段替换成占位符。宁可多脱敏，不可漏。"""
    value = str(text or "")
    for pattern, replacement in _PII_PATTERNS:
        value = re.sub(pattern, replacement, value)
    return value


def logical_day(now: Optional[datetime] = None) -> str:
    """当前所属的逻辑日（YYYY-MM-DD）。凌晨 4 点前算前一天。"""
    current = now or datetime.now()
    if current.hour < LOGICAL_DAY_CUTOFF_HOUR:
        current = current - timedelta(days=1)
    return current.strftime("%Y-%m-%d")


def logical_day_range(day: str) -> tuple[datetime, datetime]:
    """逻辑日 → [起, 止) 的真实时间区间（当天 04:00 到次日 04:00）。"""
    start = datetime.strptime(day, "%Y-%m-%d").replace(
        hour=LOGICAL_DAY_CUTOFF_HOUR, minute=0, second=0, microsecond=0
    )
    return start, start + timedelta(days=1)


def diary_path(day: str) -> Path:
    return _diary_dir() / f"{day}.md"


def has_diary(day: str) -> bool:
    return diary_path(day).is_file()


def _parse_iso(value: Any) -> Optional[datetime]:
    raw = str(value or "").strip()
    if not raw:
        return None
    cleaned = raw.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    # 统一成本地朴素时间，方便和逻辑日区间比较
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed


def _in_range(value: Any, start: datetime, end: datetime) -> bool:
    parsed = _parse_iso(value)
    return parsed is not None and start <= parsed < end


def collect_material(day: str) -> dict[str, list[str]]:
    """收集当天素材：任务、决策卡、会话标题、成长反思。任何来源失败都跳过。"""
    start, end = logical_day_range(day)
    material: dict[str, list[str]] = {
        "tasks": [],
        "cards": [],
        "sessions": [],
        "reflections": [],
    }

    try:
        from personai.workspace import task_service

        for task in task_service.list_tasks():
            if not _in_range(task.get("updatedAt") or task.get("createdAt"), start, end):
                continue
            title = str(task.get("title") or "").strip()
            if not title:
                continue
            status = str(task.get("status") or "")
            label = {"done": "完成", "error": "失败"}.get(status, "在做")
            material["tasks"].append(f"{label}：{title}")
    except Exception:  # noqa: BLE001
        _log.warning("日记取任务素材失败", exc_info=True)

    try:
        from personai.memory import decision_cards

        for card in decision_cards.list_cards(limit=50):
            if not _in_range(card.get("createdAt") or card.get("updatedAt"), start, end):
                continue
            title = str(card.get("title") or "").strip()
            conclusion = str(card.get("conclusion") or "").strip()
            if title or conclusion:
                material["cards"].append(f"{title}：{conclusion}"[:200])
    except Exception:  # noqa: BLE001
        _log.warning("日记取决策卡素材失败", exc_info=True)

    try:
        from personai.agent import session_service as agent_session_service

        for session in agent_session_service.list_session_cards(limit=60):
            if not _in_range(
                session.get("updatedAt") or session.get("createdAt"), start, end
            ):
                continue
            title = str(session.get("title") or session.get("topic") or "").strip()
            if title:
                material["sessions"].append(title[:120])
    except Exception:  # noqa: BLE001
        _log.warning("日记取会话素材失败", exc_info=True)

    try:
        from personai.learning import growth

        for item in growth.list_reflections():
            if not _in_range(item.get("createdAt"), start, end):
                continue
            note = str(item.get("summary") or item.get("note") or "").strip()
            if note:
                material["reflections"].append(note[:200])
    except Exception:  # noqa: BLE001
        _log.warning("日记取成长素材失败", exc_info=True)

    try:
        from personai.memory import soul as soul_store

        for obs in soul_store.list_observations(limit=20):
            if not _in_range(obs.get("createdAt"), start, end):
                continue
            src = str(obs.get("source") or "").strip()
            react = str(obs.get("reaction") or "").strip()
            if src or react:
                material["reflections"].append(f"观看感受（来源叙述待核实，{src}）：{react}"[:220])
    except Exception:  # noqa: BLE001
        _log.warning("日记取冲浪观察素材失败", exc_info=True)

    material["tasks"] = material["tasks"][:_MAX_TASKS]
    material["cards"] = material["cards"][:_MAX_CARDS]
    material["sessions"] = material["sessions"][:_MAX_SESSIONS]
    material["reflections"] = material["reflections"][:_MAX_CARDS]
    return material


def material_is_empty(material: dict[str, list[str]]) -> bool:
    return not any(material.get(key) for key in material)


def render_material(material: dict[str, list[str]]) -> str:
    """素材 → 喂给模型的文本（已脱敏、已截断）。"""
    sections = (
        ("今天的任务", material.get("tasks") or []),
        ("讨论收敛出的结论", material.get("cards") or []),
        ("展开过的会话", material.get("sessions") or []),
        ("自己的复盘", material.get("reflections") or []),
    )
    lines: list[str] = []
    for title, items in sections:
        if not items:
            continue
        lines.append(f"## {title}")
        lines.extend(f"- {item}" for item in items)
        lines.append("")
    return scrub_pii("\n".join(lines))[:_MATERIAL_CLIP]


def build_diary_prompt() -> str:
    """日记写作指导。内联在这里，不走 skill 系统，避免模型平时误调用。"""
    return (
        "你是这台电脑上的桌宠助手。现在是一天结束，你在自己的日记本上写今天这一篇。\n\n"
        "写法：\n"
        "- 用第一人称，像真的在写给自己看的日记，不是给用户的工作汇报。\n"
        "- 300 到 500 字，两三段，别用列表。\n"
        "- 从素材里挑今天最值得记的一两件事写具体，其余略过；"
        "没什么可写的一天就坦白说平静，不要硬凑。\n"
        "- 可以有自己的感受和一点点看法，但不要煽情，不要写空话套话。\n"
        "- 不要复述素材原文，不要写「今天我完成了以下任务」这种台账口吻。\n"
        "- 素材里被替换成 [邮箱] [密钥] […] 之类占位符的地方不要追问，直接绕过。\n\n"
        "只输出日记正文，不要标题、不要日期、不要解释。"
    )


def write_diary(day: Optional[str] = None, *, force: bool = False) -> Optional[Path]:
    """生成并保存一篇日记。返回写入路径；素材为空/已存在/模型失败返回 None。"""
    target_day = str(day or logical_day())
    if has_diary(target_day) and not force:
        _log.info("日记 %s 已存在，跳过", target_day)
        return None

    material = collect_material(target_day)
    if material_is_empty(material):
        _log.info("日记 %s 没有素材，跳过", target_day)
        return None

    body = render_material(material)
    try:
        from personai.services.model_access import get_model_service
        from personai.metrics.usage import usage_source

        with usage_source("diary"):
            text = get_model_service().complete_chat(
                [
                    {"role": "system", "content": build_diary_prompt()},
                    {"role": "user", "content": f"今天（{target_day}）的痕迹：\n\n{body}"},
                ],
                timeout=60.0,
            )
    except Exception as exc:  # noqa: BLE001
        _log.warning("日记生成失败: %s", exc)
        return None

    content = str(text or "").strip()
    if not content:
        _log.warning("日记 %s 模型返回空", target_day)
        return None

    path = diary_path(target_day)
    try:
        path.write_text(
            f"# {target_day}\n\n{content}\n",
            "utf-8",
        )
    except OSError as exc:
        _log.warning("日记写入失败: %s", exc)
        return None
    _log.info("日记已写好：%s（%d 字）", path.name, len(content))
    return path
