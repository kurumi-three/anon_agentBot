"""多 AI 圆桌讨论编排（主持人调度版）。

一个任务/主题，多个「讨论成员」（各有立场、可挂不同模型）轮流发言，由一个
**主持人 AI** 调度：看完整讨论记录后决定下一个该谁发言、何时收敛出总结。

链路：
  用户抛主题
    → 快速首轮：成员按顺序各发一轮，省掉初始主持人调度调用
    → 如仍未到上限，主持人看最近记录，输出结构化决策 {"next": <成员id> | "summary", "reason"}
    → 被点到的成员带着自己的立场 + 最近记录发言（流式）
    → 主持人判定讨论收敛 → 让某成员或主持人产出总结 → 结束

设计要点：
- 纯后台运行，所有产出通过 DiscussionEvents 回调推给 UI，绝不阻塞。
- 每个成员用各自的 ModelConfig（providerId 解析；空则用默认）。
- 主持人决策走非流式 + JSON 解析，解析失败有兜底（round-robin），绝不卡死。
- 硬性封顶 max_turns，防止主持人一直不收敛烧 token。
- 可被 cancel()：UI 关窗或用户点停时，尽快停在下一个检查点。

底座对所有成员一视同仁，这里不出现任何具体领域名词。
"""
from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from . import members as members_store
from .provider_client import (
    ModelConfig,
    complete_chat,
    resolve_model_config,
    resolve_model_config_by_id,
    stream_chat,
)

from .log import get_logger

_log = get_logger("discussion")

# 主持人每轮决策的封顶；超过就强制收敛出总结，防止无限讨论。
# 圆桌每轮至少一次主持人调用 + 一次成员流式调用，默认不能太长。
DEFAULT_MAX_TURNS = 5
# 单个成员发言 / 主持人决策的超时。
_SPEAK_TIMEOUT = 45.0
_MODERATE_TIMEOUT = 20.0

_MAX_PERSONA_CHARS = 180
_MODERATOR_RECENT_TURNS = 3
_SPEAKER_RECENT_TURNS = 4
_MODERATOR_TURN_CHARS = 320
_SPEAKER_TURN_CHARS = 520
_SUMMARY_TURN_CHARS = 700
_MODERATE_MAX_TOKENS = 96
_SPEAK_MAX_TOKENS = 220
_SUMMARY_MAX_TOKENS = 700


@dataclass
class DiscussionEvents:
    """UI 回调集合。任一为 None 表示忽略该事件。全部在后台线程里被调用，
    UI 侧需自己用信号转回主线程。"""

    on_moderator: Optional[Callable[[str], None]] = None          # 主持人旁白（决策理由）
    on_speaker_start: Optional[Callable[[str, str], None]] = None  # (member_id, name) 开始发言
    on_delta: Optional[Callable[[str, str], None]] = None          # (member_id, text) 流式片段
    on_speaker_done: Optional[Callable[[str, str], None]] = None   # (member_id, full_text)
    on_summary: Optional[Callable[[str], None]] = None             # 最终总结文本
    on_error: Optional[Callable[[str], None]] = None               # 出错信息
    on_timing: Optional[Callable[[str, float], None]] = None       # (阶段名, 秒)
    on_finished: Optional[Callable[[], None]] = None               # 整场讨论结束（无论正常/取消）


@dataclass
class _Turn:
    speaker_id: str
    speaker_name: str
    text: str


@dataclass
class Discussion:
    """一场讨论的运行态。由 run_discussion 创建并驱动。"""

    topic: str
    participants: list[dict]                  # 选中的成员（dict: id/name/persona/providerId）
    events: DiscussionEvents
    max_turns: int = DEFAULT_MAX_TURNS
    mode: str = "work"
    moderator_provider_id: str = ""           # 主持人（调度+总结）单独挂的模型；空=用默认
    _transcript: list[_Turn] = field(default_factory=list)
    _cancelled: threading.Event = field(default_factory=threading.Event)

    def cancel(self) -> None:
        self._cancelled.set()


# ---------- 提示词 ----------

def _clip_text(text: str, limit: int) -> str:
    value = " ".join((text or "").split())
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 3)] + "..."


def _participants_roster(participants: list[dict]) -> str:
    lines = []
    for p in participants:
        persona = _clip_text(p.get("persona") or "（无特定立场）", _MAX_PERSONA_CHARS)
        lines.append(f'- {p["name"]}（id={p["id"]}）：{persona}')
    return "\n".join(lines)


def _transcript_text(
    transcript: list[_Turn],
    *,
    max_turns: int | None = None,
    max_chars_per_turn: int = _SPEAKER_TURN_CHARS,
) -> str:
    if not transcript:
        return "（还没有人发言）"
    turns = transcript[-max_turns:] if max_turns is not None else transcript
    omitted = len(transcript) - len(turns)
    parts = []
    if omitted > 0:
        parts.append(f"（前面 {omitted} 轮已省略，只保留最近关键上下文以加快响应。）")
    parts.extend(
        f"【{t.speaker_name}】\n{_clip_text(t.text, max_chars_per_turn)}"
        for t in turns
    )
    return "\n\n".join(parts)


def _moderator_system(participants: list[dict], max_turns: int) -> str:
    return (
        "你是多人圆桌的主持人。目标：快速推进、避免重复、尽早收敛。\n\n"
        "参与者名单：\n"
        f"{_participants_roster(participants)}\n\n"
        f"最多 {max_turns} 轮，通常 3-5 轮内结束。每轮只选最该推进的人；"
        "观点足够、开始重复或已经能给建议时立刻 summary。\n"
        '只输出 JSON，不要多余文字：{"next":"<成员id 或 summary>","reason":"<18字以内>"}'
    )


def _moderator_user(topic: str, transcript: list[_Turn], turn_no: int, max_turns: int) -> str:
    return (
        f"讨论主题：{topic}\n\n"
        f"第 {turn_no}/{max_turns} 轮。\n\n"
        "最近讨论：\n"
        f"{_transcript_text(transcript, max_turns=_MODERATOR_RECENT_TURNS, max_chars_per_turn=_MODERATOR_TURN_CHARS)}\n\n"
        "决定下一步。信息足够或快到上限就 summary。"
    )


def _speaker_system(member: dict, topic: str, participants: list[dict]) -> str:
    persona = _clip_text(member.get("persona") or "（无特定立场，按常识发言）", _MAX_PERSONA_CHARS)
    others = "、".join(p["name"] for p in participants if p["id"] != member["id"])
    return (
        f"你是「{member['name']}」。立场/职责：{persona}\n\n"
        f"讨论主题：{topic}\n"
        f"其他参与者：{others or '（暂无）'}\n\n"
        "只说本轮发言。必须简短：2-4 句，最多 120 字。"
        "回应最近观点，给一个推进点；不要复述、不要长篇、不要替别人发言。"
    )


def _speaker_user(topic: str, transcript: list[_Turn]) -> str:
    return (
        "最近讨论：\n"
        f"{_transcript_text(transcript, max_turns=_SPEAKER_RECENT_TURNS, max_chars_per_turn=_SPEAKER_TURN_CHARS)}\n\n"
        "现在轮到你。直接给本轮发言。"
    )


def _summary_system(topic: str, participants: list[dict]) -> str:
    return (
        "你是圆桌主持人，现在做收敛总结。\n"
        f"讨论主题：{topic}\n\n"
        "用短小结构输出：主要观点、共识/分歧、下一步建议。"
        "控制在 600 字以内，客观中立。"
    )


# ---------- 决策解析 ----------

def _parse_decision(raw: str, participant_ids: set[str]) -> Optional[str]:
    """从主持人输出里解析出 next（成员id 或 'summary'）。解析失败返回 None。"""
    if not raw:
        return None
    text = raw.strip()
    # 容错：可能裹在 ```json ... ``` 或夹带前后文字里，抠出第一个 {...}
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if m:
        try:
            obj = json.loads(m.group(0))
            nxt = obj.get("next")
            if isinstance(nxt, str):
                nxt = nxt.strip()
                if nxt == "summary" or nxt in participant_ids:
                    return nxt
        except json.JSONDecodeError:
            pass
    # 再兜底：纯文本里直接命中某个 id 或 summary
    if "summary" in text.lower():
        return "summary"
    for pid in participant_ids:
        if pid in text:
            return pid
    return None


def _member_config(member: dict) -> Optional[ModelConfig]:
    """成员挂的模型配置：有 providerId 用它，否则返回 None 让调用方用默认。"""
    return resolve_model_config_by_id(member.get("providerId"))


def _emit_timing(ev: DiscussionEvents, label: str, started_at: float) -> None:
    if ev.on_timing:
        ev.on_timing(label, max(0.0, time.perf_counter() - started_at))


# ---------- 编排主循环 ----------

def _run(disc: Discussion) -> None:
    total_started = time.perf_counter()
    ev = disc.events
    participants = disc.participants
    pid_set = {p["id"] for p in participants}
    pid_to_member = {p["id"]: p for p in participants}
    # 默认配置只解析一次，给没挂模型的成员共用。
    try:
        default_cfg = resolve_model_config(disc.mode)
    except Exception as e:  # noqa: BLE001
        if ev.on_error:
            ev.on_error(f"没有可用的模型配置：{e}")
        _emit_timing(ev, "圆桌总耗时", total_started)
        if ev.on_finished:
            ev.on_finished()
        return

    # 主持人（调度 + 总结）单独挂的模型；没指定 / 解析不到则回退默认。
    moderator_cfg = resolve_model_config_by_id(disc.moderator_provider_id) or default_cfg

    last_speaker: Optional[str] = None
    rr_index = 0  # round-robin 兜底游标
    warmup_order = [p["id"] for p in participants[: disc.max_turns]]

    try:
        for turn_no in range(1, disc.max_turns + 1):
            if disc._cancelled.is_set():
                break

            # —— 快速首轮 ——
            # 圆桌最慢的部分是“主持人决策 + 成员发言”串行循环。
            # 初始阶段先让成员按顺序各发一轮，省掉不必要的主持人模型调用；
            # 基础观点齐了之后再交给主持人判断是否追加或收敛。
            if turn_no <= len(warmup_order):
                decision = warmup_order[turn_no - 1]
                if turn_no == 1 and ev.on_moderator:
                    ev.on_moderator("快速首轮：先让成员按顺序各发一轮。")
            else:
                # —— 主持人决策 ——
                decision = _moderate(disc, moderator_cfg, turn_no)
                if disc._cancelled.is_set():
                    break

                if decision is None:
                    # 主持人决策不可用 → round-robin 兜底，避开刚发言的人。
                    ordered = [p["id"] for p in participants]
                    if last_speaker in ordered and len(ordered) > 1:
                        start = (ordered.index(last_speaker) + 1) % len(ordered)
                        decision = ordered[start]
                    else:
                        decision = ordered[rr_index % len(ordered)]
                    rr_index += 1

            if decision == "summary":
                break

            member = pid_to_member.get(decision)
            if member is None:
                continue
            # 决策理由已在 _moderate 里通过 on_moderator 推送，这里直接发言。
            _speak(disc, member, default_cfg)
            last_speaker = member["id"]

        # —— 收敛总结 ——
        if not disc._cancelled.is_set():
            _summarize(disc, moderator_cfg)
    except Exception as e:  # noqa: BLE001
        if ev.on_error:
            ev.on_error(f"讨论出错：{e}")
    finally:
        _emit_timing(ev, "圆桌总耗时", total_started)
        if ev.on_finished:
            ev.on_finished()


def _moderate(disc: Discussion, default_cfg: ModelConfig, turn_no: int) -> Optional[str]:
    """主持人决策一轮。把理由通过 on_moderator 推给 UI，返回 next。"""
    ev = disc.events
    pid_set = {p["id"] for p in disc.participants}
    messages = [
        {"role": "system", "content": _moderator_system(disc.participants, disc.max_turns)},
        {
            "role": "user",
            "content": _moderator_user(disc.topic, disc._transcript, turn_no, disc.max_turns),
        },
    ]
    started = time.perf_counter()
    try:
        raw = complete_chat(
            messages,
            mode=disc.mode,
            config=default_cfg,
            max_tokens=_MODERATE_MAX_TOKENS,
            timeout=_MODERATE_TIMEOUT,
            should_stop=disc._cancelled.is_set,
        )
    except Exception as e:  # noqa: BLE001
        _emit_timing(ev, "主持人判断失败", started)
        _log.warning(f"主持人决策失败，将走兜底: {e}")
        return None
    _emit_timing(ev, "主持人判断", started)

    decision = _parse_decision(raw, pid_set)
    # 推送主持人旁白（理由），让用户看到调度过程。
    reason = _extract_reason(raw)
    if reason and ev.on_moderator:
        ev.on_moderator(reason)
    return decision


def _extract_reason(raw: str) -> str:
    m = re.search(r"\{.*\}", raw or "", re.DOTALL)
    if m:
        try:
            obj = json.loads(m.group(0))
            r = obj.get("reason")
            if isinstance(r, str) and r.strip():
                return r.strip()
        except json.JSONDecodeError:
            pass
    return ""


def _speak(disc: Discussion, member: dict, default_cfg: ModelConfig) -> None:
    ev = disc.events
    if ev.on_speaker_start:
        ev.on_speaker_start(member["id"], member["name"])

    cfg = _member_config(member) or default_cfg
    messages = [
        {"role": "system", "content": _speaker_system(member, disc.topic, disc.participants)},
        {"role": "user", "content": _speaker_user(disc.topic, disc._transcript)},
    ]

    def on_delta(text: str) -> None:
        if ev.on_delta:
            ev.on_delta(member["id"], text)

    started = time.perf_counter()
    try:
        full = stream_chat(
            messages,
            mode=disc.mode,
            config=cfg,
            on_delta=on_delta,
            should_stop=disc._cancelled.is_set,
            max_tokens=_SPEAK_MAX_TOKENS,
            timeout=_SPEAK_TIMEOUT,
        )
    except Exception as e:  # noqa: BLE001
        _emit_timing(ev, f"{member['name']} 发言失败", started)
        full = f"（{member['name']} 发言失败：{e}）"
        if ev.on_delta:
            ev.on_delta(member["id"], full)
    else:
        _emit_timing(ev, f"{member['name']} 发言", started)

    disc._transcript.append(_Turn(member["id"], member["name"], full))
    if ev.on_speaker_done:
        ev.on_speaker_done(member["id"], full)


def _summarize(disc: Discussion, default_cfg: ModelConfig) -> None:
    ev = disc.events
    messages = [
        {"role": "system", "content": _summary_system(disc.topic, disc.participants)},
        {
            "role": "user",
            "content": "讨论记录：\n"
            + _transcript_text(disc._transcript, max_turns=None, max_chars_per_turn=_SUMMARY_TURN_CHARS),
        },
    ]
    started = time.perf_counter()
    try:
        text = complete_chat(
            messages,
            mode=disc.mode,
            config=default_cfg,
            max_tokens=_SUMMARY_MAX_TOKENS,
            timeout=_SPEAK_TIMEOUT,
            should_stop=disc._cancelled.is_set,
        )
    except Exception as e:  # noqa: BLE001
        _emit_timing(ev, "总结失败", started)
        text = f"（生成总结失败：{e}）"
    else:
        _emit_timing(ev, "总结", started)
    if ev.on_summary:
        ev.on_summary(text)


def run_discussion(
    topic: str,
    participants: list[dict],
    events: DiscussionEvents,
    *,
    max_turns: int = DEFAULT_MAX_TURNS,
    mode: str = "work",
    moderator_provider_id: Optional[str] = None,
) -> Discussion:
    """启动一场讨论，立即返回 Discussion 句柄（可 cancel）；编排在后台线程跑。

    moderator_provider_id 显式给定则用它当主持人模型；为 None 时读取保存的偏好
    （app-config.json 的 moderatorProviderId）；空字符串表示用默认模型。
    """
    mod_id = moderator_provider_id if moderator_provider_id is not None else get_moderator_provider_id()
    disc = Discussion(
        topic=topic.strip(),
        participants=list(participants),
        events=events,
        max_turns=max_turns,
        mode=mode,
        moderator_provider_id=mod_id or "",
    )
    threading.Thread(target=_run, args=(disc,), daemon=True).start()
    return disc


# ---------- 主持人模型偏好（存 app-config.json） ----------

def _app_config_path():
    from .config import get_personai_dir
    return get_personai_dir() / "app-config.json"


def get_moderator_provider_id() -> str:
    """读保存的主持人模型 providerId（空=用默认）。读不到返回空。"""
    try:
        data = json.loads(_app_config_path().read_text("utf-8"))
        if isinstance(data, dict):
            v = data.get("moderatorProviderId")
            if isinstance(v, str):
                return v
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return ""


def set_moderator_provider_id(provider_id: str) -> None:
    """保存主持人模型 providerId，merge 写回 app-config.json（不动其它键）。"""
    path = _app_config_path()
    try:
        data = json.loads(path.read_text("utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        data = {}
    data["moderatorProviderId"] = (provider_id or "").strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(path)
