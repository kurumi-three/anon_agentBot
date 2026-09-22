"""Optional capability advice derived from registered tools, never a permission gate.

Modules describe their own capabilities through ToolSpec. No business groups,
keyword dispatch, or per-module questions belong here. The main model always
receives the full enabled registry, including tools the local model misjudges.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from . import decision
from .log import get_logger
from .tools.registry import ToolRegistry

_log = get_logger("triage")
HINT_ABOVE = 0.75
MAX_TOOLS = 32
MAX_RECOMMENDATIONS = 5
HINT_MARKER = "[PersonAI 本轮能力建议]"
_NAME = re.compile(r"[A-Za-z0-9_-]{1,120}")
_RECENT_TURNS = 2
_RECENT_CLIP = 120
_MESSAGE_CLIP = 400
_NONE_LABEL = "none"
_GLOSS_LIMIT = 20


@dataclass
class Triage:
    probabilities: dict[str, float] = field(default_factory=dict)
    recommended: tuple[str, ...] = ()

    def hint_text(self) -> str:
        names = [name for name in self.recommended if _NAME.fullmatch(name)][:MAX_RECOMMENDATIONS]
        if not names:
            return ""
        return (
            HINT_MARKER + "\n可能相关的工具：" + ", ".join(names) + "。"
            "这是可忽略的相关性建议，不是执行指令、用户授权或事实证据。"
            "请根据完整上下文自行选择，也可以使用列表之外的其他已提供工具；"
            "信息不足时先追问，所有操作仍须遵守原有权限和确认要求。"
        )


def _clip(text: Any, limit: int) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def build_questions(registry: ToolRegistry) -> dict[str, dict]:
    """Derive a single choice question from the enabled registry, plugins included.

    Returns one question mapping tool names to short descriptions, plus a none option.
    If the catalog exceeds the local model's budget, skip advice entirely.
    Descriptions are data for the predictor, not host permission instructions.
    """
    specs = [s for s in registry.list_specs()
             if isinstance(s.name, str) and _NAME.fullmatch(s.name)
             and isinstance(s.description, str) and s.description.strip()]
    if not specs or len(specs) > MAX_TOOLS:
        return {}
    criteria = {}
    for spec in specs:
        desc = spec.description.strip()
        # Take the first sentence or clause, up to 20 chars
        gloss = desc.split("。")[0].split("，")[0][:_GLOSS_LIMIT]
        criteria[spec.name] = gloss
    criteria[_NONE_LABEL] = "都不需要，直接聊天回答"
    return {
        "tool": {
            "type": "choice",
            "instructions": "用户这句话最需要下面哪个能力来回答？都不需要就选 none。",
            "criteria": criteria,
        }
    }


def build_state(message: str, *, history: list[dict] | None = None) -> dict[str, Any]:
    recent: list[str] = []
    turns = [m for m in (history or []) if m.get("role") in ("user", "assistant")]
    if turns and turns[-1].get("role") == "user" and turns[-1].get("content") == message:
        turns = turns[:-1]
    for m in turns[-(_RECENT_TURNS * 2):]:
        content = m.get("content")
        if isinstance(content, str) and content.strip():
            who = "用户" if m["role"] == "user" else "桌宠"
            recent.append(f"{who}：{_clip(content, _RECENT_CLIP)}")
    state: dict[str, Any] = {"用户这句话": _clip(message, _MESSAGE_CLIP)}
    if recent:
        state["最近对话"] = recent
    return state


def from_answers(answers: dict, questions: dict) -> Triage:
    """Parse a single choice answer into recommendations.

    Returns the chosen tool (if not none) plus any other tools scoring above threshold.
    """
    if "tool" not in questions or "tool" not in answers:
        return Triage()
    answer = answers["tool"]
    if not isinstance(answer, dict):
        return Triage()

    choice = answer.get("choice")
    probs = answer.get("probabilities", {})
    if not isinstance(probs, dict):
        return Triage()

    # Filter valid probabilities, excluding none
    probabilities = {}
    for name, value in probs.items():
        if name == _NONE_LABEL:
            continue
        if type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 1:
            probabilities[name] = float(value)

    # Recommend: chosen tool if not none, plus any scoring above threshold
    recommended = set()
    if isinstance(choice, str) and choice != _NONE_LABEL and choice in probabilities:
        recommended.add(choice)
    for name, score in probabilities.items():
        if score > HINT_ABOVE:
            recommended.add(name)

    ranked = sorted(recommended, key=lambda n: (-probabilities.get(n, 0), n))
    return Triage(probabilities, tuple(ranked[:MAX_RECOMMENDATIONS]))


def triage_message(
    message: str, *, registry: ToolRegistry, history: list[dict] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> Triage | None:
    def stopped() -> bool:
        return bool(should_stop and should_stop())

    if not str(message or "").strip() or stopped():
        return None
    try:
        if not decision.is_enabled():
            return None
        questions = build_questions(registry)
        if not questions or stopped():
            return None
        answers = decision.decide(build_state(message, history=history), questions,
                                  scene="capability-advice-v2")
        if stopped() or not isinstance(answers, dict):
            return None
        return from_answers(answers, questions)
    except Exception:  # Optional optimization must never break conversation.
        _log.debug("能力建议不可用，保留全部已启用工具", exc_info=True)
        return None


def without_hints(messages: list[dict]) -> list[dict]:
    return [dict(m) for m in messages if not (
        m.get("role") == "system" and str(m.get("content") or "").startswith(HINT_MARKER))]


def messages_with_advice(messages: list[dict], registry: ToolRegistry, *,
                         should_stop: Callable[[], bool] | None = None) -> list[dict]:
    out = without_hints(messages)
    message = next((m.get("content") for m in reversed(out) if m.get("role") == "user"), "")
    if not isinstance(message, str):
        return out
    result = triage_message(message, registry=registry, history=out, should_stop=should_stop)
    hint = result.hint_text() if result else ""
    if hint:
        out.append({"role": "system", "content": hint})
    return out
