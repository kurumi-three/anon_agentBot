"""消息分诊：用户每句话进来先过一遍本地决策层，决定本轮怎么喂主模型。

对用户完全透明——不多问一句、不多回一个字。分诊结果只影响两件事：
  1. **收窄工具表**：模型确信这句话用不到某组工具（联网 / 看屏幕 / 翻工作区）时，
     本轮不把这组工具的 schema 发给主模型。少发 schema = 少 token、少误触；
     拿不准一律保留，所以分诊层挂了或没装，行为与现在完全一致。
  2. **一行提示**：模型确信需要某组工具时，在 system 末尾加一句「本轮判断：需要联网
     查最新信息」，让主模型直接去做，而不是先反问用户「要我查一下吗」。

只做「收窄 + 提示」不做「拦截」，是有意为之：分诊模型（Laya 零样本）不够准，
让它有一票否决权会把真需要的工具藏掉；让它只在高置信时发言，错了代价也很小。

问题集写在这里当契约，加维度就是加一条 question + 一组工具名。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from . import decision
from .log import get_logger
from .tools.registry import ToolRegistry

_log = get_logger("triage")

# 三组可收窄的工具。不在任何组里的工具（记忆、系统状态、定时任务…）永远保留。
TOOL_GROUPS: dict[str, frozenset[str]] = {
    "web": frozenset({"web_search", "web_fetch"}),
    "screen": frozenset({"get_screen_summary", "detect_game_state", "ocr_extract_text"}),
    "workspace": frozenset({"list_files", "read_file", "search_workspace", "get_code_context"}),
}

QUESTIONS: dict[str, dict[str, Any]] = {
    "web": {
        "type": "noul",
        "instructions": "回答这句话需要上网搜索或打开网页获取最新、外部的信息吗？",
    },
    "screen": {
        "type": "noul",
        "instructions": "这句话在问用户当前屏幕上、正在玩或正在看的内容吗？",
    },
    "workspace": {
        "type": "noul",
        "instructions": "这句话在问用户当前项目里的代码、文件或最近的改动吗？",
    },
}

# noul 是「为真概率」。低于 DROP 认定不需要 → 摘掉工具；高于 HINT 认定需要 → 加提示。
# typed-decisions 检查点的概率很保守(20 句中文实测都落在 0.05~0.66):0.25 会误摘
# 「帮我看看这段代码为什么报错」的工作区(0.249),0.2 不会;0.75 的提示门槛它基本够不到,
# 所以这个检查点的实际价值在收窄,提示只是给更激进的检查点留的口子。
DROP_BELOW = 0.2
HINT_ABOVE = 0.75

_HINTS = {
    "web": "本轮判断：用户需要最新或外部信息，直接用联网工具查，不要先反问要不要查。",
    "screen": "本轮判断：用户在问屏幕上的内容，直接读屏幕摘要回答，不要先反问。",
    "workspace": "本轮判断：用户在问当前项目的代码或文件，直接用工作区工具查看，不要先反问。",
}

_RECENT_TURNS = 2
_RECENT_CLIP = 120
_MESSAGE_CLIP = 400


@dataclass
class Triage:
    """分诊结果。probabilities 是各组「需要」的概率；drop/hint 是按阈值算好的结论。"""

    probabilities: dict[str, float] = field(default_factory=dict)
    drop: frozenset[str] = frozenset()
    hint: frozenset[str] = frozenset()

    def dropped_tools(self) -> frozenset[str]:
        names: set[str] = set()
        for group in self.drop:
            names |= TOOL_GROUPS.get(group, frozenset())
        return frozenset(names)

    def hint_text(self) -> str:
        return "\n".join(_HINTS[g] for g in sorted(self.hint) if g in _HINTS)


def _clip(text: Any, limit: int) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def build_state(
    message: str,
    *,
    history: Optional[list[dict]] = None,
) -> dict[str, Any]:
    """把「这句话 + 最近两轮」压成给决策模型看的 state。故意很短。

    试过把前台窗口标题也放进去(「用户前台窗口」字段):typed-decisions 检查点会把
    二十句话全部判成 0.5 上下,一组不摘、一句不提示,等于没接。零样本下它分不清
    窗口标题是背景还是问题本身,所以不放;将来有微调数据再考虑。
    """
    recent: list[str] = []
    turns = list(history or [])
    # 调用方通常把「这句话」也追加进了 history,末尾那条重复的用户消息不再算最近对话
    if turns and turns[-1].get("role") == "user" and turns[-1].get("content") == message:
        turns = turns[:-1]
    for m in turns[-(_RECENT_TURNS * 2):]:
        role = m.get("role")
        if role not in ("user", "assistant"):
            continue
        content = m.get("content")
        if not isinstance(content, str) or not content.strip():
            continue
        who = "用户" if role == "user" else "桌宠"
        recent.append(f"{who}：{_clip(content, _RECENT_CLIP)}")
    state: dict[str, Any] = {"用户这句话": _clip(message, _MESSAGE_CLIP)}
    if recent:
        state["最近对话"] = recent
    return state


def from_answers(answers: dict[str, Any]) -> Triage:
    probs: dict[str, float] = {}
    for group in TOOL_GROUPS:
        ans = answers.get(group)
        if not isinstance(ans, dict):
            continue
        try:
            probs[group] = float(ans.get("noul"))
        except (TypeError, ValueError):
            continue
    drop = frozenset(g for g, p in probs.items() if p < DROP_BELOW)
    hint = frozenset(g for g, p in probs.items() if p > HINT_ABOVE)
    return Triage(probabilities=probs, drop=drop, hint=hint)


def triage_message(
    message: str,
    *,
    history: Optional[list[dict]] = None,
) -> Optional[Triage]:
    """分诊入口。决策层不可用 / 关着 / 出错 → None，调用方按原样走。"""
    text = str(message or "").strip()
    if not text:
        return None
    try:
        answers = decision.decide(
            build_state(text, history=history),
            QUESTIONS,
            scene="triage",
        )
    except Exception as exc:  # noqa: BLE001 — 分诊永远不能拖垮对话
        _log.warning("分诊失败，按不分诊处理: %s", exc)
        return None
    if not answers:
        return None
    result = from_answers(answers)
    if result.drop or result.hint:
        _log.info(
            "分诊 %s → 摘掉 %s / 提示 %s",
            {g: round(p, 2) for g, p in result.probabilities.items()},
            sorted(result.drop) or "-",
            sorted(result.hint) or "-",
        )
    return result


def narrow_registry(registry: ToolRegistry, triage: Optional[Triage]) -> ToolRegistry:
    """按分诊结果返回一个只含本轮该发给模型的工具的新表；不改原表。"""
    if triage is None or not triage.drop:
        return registry
    dropped = triage.dropped_tools()
    narrowed = ToolRegistry()
    for spec in registry.list_specs():
        if spec.name not in dropped:
            narrowed.register(spec)
    return narrowed
