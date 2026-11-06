"""对话习惯（procedural memory）——桌宠怎么跟你说话。

与 `memory.py` 的分工：那边记**事实**（用什么工具、项目架构、重要日期），
属于 semantic memory；这里记**怎么跟这个人打交道**（回复多长、什么语气、
要不要每次确认），属于 procedural memory。

为什么必须分开：两者的成立条件不同。事实说一次就成立——「我用 Unity」记下即可；
习惯要反复出现才成立——一句「这次短点」不该变成永久规则。`memory.py` 的抽取
提示词正因如此明确禁止记一次性要求，那条规则是对的，但也把真实的长期习惯一起挡在外面。
所以这里用**证据计数**：够了才生效，出现反例会被推翻。

三层学习（都在对话结束后的后台线程里跑，任何一层失败都不影响对话）：
  1. 明确反馈（规则）——「太长了」「说人话」，一次即达标，最强信号
  2. 机械统计（规则）——消息长度/语音占比/活跃时段，样本够了才下结论，不依赖 provider
  3. LLM 归纳——从整轮对话里看互动偏好，弱信号，要两次独立命中

存储 `.personai/memory/conversation-habits.json`，与 memory.py 同构：
原子写 + 损坏隔离 + 写锁。开关 `conversationHabitsEnabled` 独立于 `autoMemoryEnabled`——
用户可能要事实记忆但不想被揣摩性格。
"""
from __future__ import annotations

from personai.common.storage import serialized_app_config

import json
from personai.common.storage import read_json
import re
import threading
from datetime import datetime, timezone
from typing import Any, Optional

from contextlib import nullcontext
from personai.config import atomic_write_json, get_personai_dir, load_json_guarded
from personai.common.log import get_logger

_log = get_logger("conversation_habits")

SCHEMA_VERSION = 1

# 证据达到此值才注入提示词。明确反馈一次 +2 直接达标；
# 统计/LLM 每次 +1，要两次独立命中——单次巧合不算习惯。
ACTIVATE_THRESHOLD = 2
EVIDENCE_EXPLICIT = 2
EVIDENCE_WEAK = 1
# 证据上限：封顶后仍能被反例推翻，否则老习惯攒够分数就再也改不动了
MAX_EVIDENCE = 5
# 习惯条数上限。习惯按维度存,_DIMENSIONS 只有 7 个,正常跑不满——
# 这是防御性的:维度表以后扩充、或存储被外部写脏时兜住注入窗口。
MAX_HABITS = 12

# 统计层下结论所需的最小样本量：前几轮就断言「你说话很短」太草率
MIN_SAMPLES_FOR_STATS = 20
SHORT_MESSAGE_CHARS = 20
VOICE_RATIO_THRESHOLD = 0.7

_save_lock = threading.Lock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _store_path() -> Any:
    return get_personai_dir() / "memory" / "conversation-habits.json"


def _empty_store() -> dict:
    return {
        "version": SCHEMA_VERSION,
        "signals": {
            "msgCount": 0,
            "totalChars": 0,
            "voiceCount": 0,
            "typedCount": 0,
            "hourHistogram": {},
            "updatedAt": None,
        },
        "habits": {},
    }


# ── 习惯维度表 ──
# key → (中文维度名, 该维度下互斥的取值集合)
# 互斥意味着：同一维度记入新值时，旧值就是反例，要递减。
_DIMENSIONS: dict[str, str] = {
    "reply_length": "回复长度",
    "tone": "语气",
    "autonomy": "自主程度",
    "structure": "回复结构",
    "active_hours": "活跃时段",
    "input_mode": "输入方式",
    "topic_interest": "话题偏好",
    # 风格观察学习（参考 MaiBot learn_style）：从用户自己的发言里
    # 提取「场景 → 句式」规律，anon 越聊越像用户本人。
    "phrase_style": "口头禅与句式",
}

# 明确反馈规则表：(正则, 维度, 写入值)
# 用户直接说出口的风格要求——最可靠的信号，命中一次就够。
_FEEDBACK_RULES: list[tuple[str, str, str]] = [
    (r"太长|长话短说|简短|短一点|短点|说重点|别废话|少废话|直接说结论|结论先行",
     "reply_length", "回复要简短，先给结论，别铺垫"),
    (r"详细点|详细一点|展开说|说清楚点|多解释|讲细一点",
     "reply_length", "回复可以详细展开，多做解释"),
    (r"说人话|别这么正式|随意点|放松点|别太客气|自然点",
     "tone", "用口语化、轻松的语气，别端着"),
    (r"正式一点|专业点|严肃点|别开玩笑",
     "tone", "用正式、专业的语气"),
    (r"别老问|不用确认|直接做|自己决定|别问我|放手去做",
     "autonomy", "少确认少提问，能自己判断的直接做"),
    (r"先问我|做之前问|别自作主张|要确认",
     "autonomy", "动手前先确认，别自作主张"),
    (r"列个清单|用列表|分点说|条理点|列出来",
     "structure", "用分点/列表组织回复"),
    (r"别列清单|别分点|连着说|整段说",
     "structure", "用连贯段落回复，别硬分点"),
]

# 同一维度内互为反例的规则对：命中其一时，另一方的旧结论要递减。
# 靠维度互斥自动推导，不用手工维护配对表。


def load_store(*, path=None) -> dict:
    """读存储；缺失返回空结构，损坏则隔离现场后返回空结构。"""
    data = load_json_guarded(path if path is not None else _store_path(), None)
    return _normalize(data) if data is not None else _empty_store()


def _normalize(data: Any) -> dict:
    base = _empty_store()
    if not isinstance(data, dict):
        return base
    signals = data.get("signals")
    if isinstance(signals, dict):
        for key, default in base["signals"].items():
            value = signals.get(key)
            if isinstance(value, type(default)) or (
                default is None and value is not None
            ):
                base["signals"][key] = value
        hist = signals.get("hourHistogram")
        base["signals"]["hourHistogram"] = hist if isinstance(hist, dict) else {}
    habits = data.get("habits")
    if isinstance(habits, dict):
        base["habits"] = {
            k: v for k, v in habits.items() if isinstance(v, dict) and v.get("value")
        }
    if isinstance(data.get('learningReceipts'), dict):
        base['learningReceipts'] = data['learningReceipts']
    return base


def save_store(store: dict) -> None:
    with _save_lock:
        atomic_write_json(_store_path(), store)


# ── 开关 ──

def _app_config_path() -> Any:
    return get_personai_dir() / "app-config.json"


def is_enabled() -> bool:
    """习惯学习是否开启。缺省/读不到都视为开启。"""
    try:
        data = read_json(_app_config_path())
        if isinstance(data, dict) and "conversationHabitsEnabled" in data:
            return bool(data["conversationHabitsEnabled"])
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return True


@serialized_app_config
def set_enabled(enabled: bool) -> None:
    """开/关习惯学习，merge 写回 app-config.json（不动其它配置）。"""
    path = _app_config_path()
    with _save_lock:
        try:
            data = read_json(path)
            if not isinstance(data, dict):
                data = {}
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            data = {}
        data["conversationHabitsEnabled"] = bool(enabled)
        atomic_write_json(path, data)


# ── 证据机制 ──

def _evict(habits: dict) -> None:
    """超上限时淘汰：证据最少优先，同证据更旧优先。"""
    while len(habits) > MAX_HABITS:
        victim = min(
            habits.items(),
            key=lambda kv: (
                int(kv[1].get("evidence", 1) or 1),
                str(kv[1].get("updatedAt") or ""),
            ),
        )[0]
        del habits[victim]


def reinforce(
    store: dict,
    dimension: str,
    value: str,
    *,
    weight: int = EVIDENCE_WEAK,
    source: str = "llm",
) -> bool:
    """给一条习惯加证据（就地修改 store）。返回是否有变化。

    同维度记入**不同**取值时，旧结论作为反例递减：习惯是会变的，
    用户从「爱看详细解释」变成「只要结论」，旧规则必须能被推翻。
    """
    if dimension not in _DIMENSIONS or not str(value or "").strip():
        return False
    value = str(value).strip()
    habits = store.setdefault("habits", {})
    now = _now_iso()

    existing = habits.get(dimension)
    if existing and str(existing.get("value", "")).strip() != value:
        # 同维度换了结论：先削弱旧的，归零才让位——避免一次噪声就翻盘
        remaining = int(existing.get("evidence", 1) or 1) - weight
        if remaining > 0:
            existing["evidence"] = remaining
            existing["active"] = remaining >= ACTIVATE_THRESHOLD
            existing["updatedAt"] = now
            return True
        del habits[dimension]
        existing = None

    if existing:
        evidence = min(MAX_EVIDENCE, int(existing.get("evidence", 1) or 1) + weight)
        existing["evidence"] = evidence
        existing["active"] = evidence >= ACTIVATE_THRESHOLD
        existing["updatedAt"] = now
        # 来源升级：统计推断被用户明说印证过，就记成明确反馈
        if source == "user_feedback":
            existing["source"] = source
        return True

    habits[dimension] = {
        "value": value,
        "evidence": weight,
        "source": source,
        "active": weight >= ACTIVATE_THRESHOLD,
        "firstSeenAt": now,
        "updatedAt": now,
    }
    _evict(habits)
    return True


# ── 第一层：明确反馈（规则） ──

def learn_from_feedback(user_message: str, *, should_stop=lambda: False, commit_guard=nullcontext, source_turn_id="") -> int:
    """从用户消息里匹配风格指令。返回命中条数。

    「太长了」「说人话」这类是用户直接说出口的要求，比任何推断都可靠，
    一次 +2 直接达标生效。不依赖 LLM——provider 挂了也照学。
    """
    destination = _store_path()
    if not is_enabled():
        return 0
    text = str(user_message or "")
    if not text.strip():
        return 0
    hits: list[tuple[str, str]] = []
    for pattern, dimension, value in _FEEDBACK_RULES:
        if re.search(pattern, text):
            # 同维度只取第一条命中，避免一句话里正反都匹配时互相抵消
            if any(d == dimension for d, _ in hits):
                continue
            hits.append((dimension, value))
    if not hits:
        return 0

    with commit_guard(), _save_lock:
        if should_stop() or not is_enabled() or _store_path() != destination:
            return 0
        store = load_store(path=destination)
        receipts = store.setdefault('learningReceipts', {})
        if source_turn_id:
            done = receipts.setdefault(source_turn_id, [])
            if 'feedback' in done:
                return 0
            done.append('feedback')
        changed = 0
        for dimension, value in hits:
            if reinforce(
                store, dimension, value,
                weight=EVIDENCE_EXPLICIT, source="user_feedback",
            ):
                changed += 1
        if changed or source_turn_id:
            atomic_write_json(destination, store)
    return changed


# ── 第二层：机械统计 ──

def record_turn(user_message: str, *, via_voice: bool = False, should_stop=lambda: False, commit_guard=nullcontext, source_turn_id="") -> None:
    """记录一轮的可统计信号，并在样本足够时推导习惯。

    纯计数，不调模型。样本量没到 MIN_SAMPLES_FOR_STATS 就只累积不下结论。
    """
    destination = _store_path()
    if not is_enabled():
        return
    text = str(user_message or "").strip()
    if not text:
        return
    hour = str(datetime.now().hour)

    with commit_guard(), _save_lock:
        if should_stop() or not is_enabled() or _store_path() != destination:
            return 0
        store = load_store(path=destination)
        receipts = store.setdefault('learningReceipts', {})
        if source_turn_id:
            done = receipts.setdefault(source_turn_id, [])
            if 'stats' in done:
                return 0
            done.append('stats')
        signals = store.setdefault("signals", _empty_store()["signals"])
        signals["msgCount"] = int(signals.get("msgCount", 0) or 0) + 1
        signals["totalChars"] = int(signals.get("totalChars", 0) or 0) + len(text)
        if via_voice:
            signals["voiceCount"] = int(signals.get("voiceCount", 0) or 0) + 1
        else:
            signals["typedCount"] = int(signals.get("typedCount", 0) or 0) + 1
        hist = signals.setdefault("hourHistogram", {})
        hist[hour] = int(hist.get(hour, 0) or 0) + 1
        signals["updatedAt"] = _now_iso()

        _derive_from_signals(store)
        atomic_write_json(destination, store)


def _derive_from_signals(store: dict) -> None:
    """样本够了就把统计规律转成习惯条目（就地修改 store）。"""
    signals = store.get("signals", {})
    count = int(signals.get("msgCount", 0) or 0)
    if count < MIN_SAMPLES_FOR_STATS:
        return

    avg = int(signals.get("totalChars", 0) or 0) / max(1, count)
    if avg < SHORT_MESSAGE_CHARS:
        reinforce(
            store, "reply_length",
            "回复要简短，先给结论，别铺垫",
            source="statistical",
        )

    voice = int(signals.get("voiceCount", 0) or 0)
    if voice / max(1, count) > VOICE_RATIO_THRESHOLD:
        reinforce(
            store, "input_mode",
            "常用语音说话，回复要口语化、句子短，避免大段文字和代码块",
            source="statistical",
        )

    hist = signals.get("hourHistogram") or {}
    if hist:
        peak = max(hist.items(), key=lambda kv: int(kv[1] or 0))
        if int(peak[1] or 0) >= count * 0.4:
            reinforce(
                store, "active_hours",
                f"常在 {peak[0]} 点前后找你聊天",
                source="statistical",
            )


# ── 第三层：LLM 归纳 ──

def _habit_extraction_prompt() -> str:
    dims = "、".join(f"{k}（{v}）" for k, v in _DIMENSIONS.items())
    return (
        "你是对话习惯观察器。只输出 JSON，不要任何说明文字或 markdown 代码块。\n\n"
        "任务：从这一轮对话里，看用户展现了什么**互动偏好**——他希望助手"
        "怎么跟他说话。**不要**抽取事实性内容（用什么工具、项目是什么、"
        "什么时候截止），那些由另一套记忆负责。\n\n"
        "Schema：\n"
        '{ "habits": [ { "dimension": "<下列之一>", "value": "<一句话描述助手该怎么做>" } ] }\n\n'
        f"可用维度：{dims}\n\n"
        "规则（核心：宁可不报，不可错报）：\n"
        "- 只在用户明显表现出倾向时输出；普通问答不输出。\n"
        "- value 写成给助手的指令（「回复要简短」），不是对用户的描述。\n"
        "- phrase_style 维度特殊：提取用户自己的口头禅和惯用句式，value 写成\n"
        "  「当 <场景> 时，用 <句式>」的格式（如「表达惊叹时用『我嘞个』」）。\n"
        "  只提取用户自己用过的、有辨识度的表达，不要归纳通用句式。\n"
        "- 一轮最多 2 条。没有就返回 { \"habits\": [] }，空数组是常态。\n"
        "- 不要因为用户这一次问得短/长就下结论，那是内容不是习惯。\n\n"
        "示例：\n"
        "用户：你能不能别每次都问我一遍，烦死了\n"
        '→ { "dimension": "autonomy", "value": "少确认少提问，能自己判断的直接做" }\n\n'
        "用户：这游戏也太好玩了吧我嘞个\n"
        '→ { "dimension": "phrase_style", "value": "表达惊叹时用『我嘞个』" }\n\n'
        "用户：帮我看看这个报错 → 普通请求，输出空数组"
    )


def _parse_habits(raw: str) -> list[tuple[str, str]]:
    trimmed = str(raw or "").strip()
    trimmed = re.sub(r"^```(?:json)?\s*", "", trimmed, flags=re.IGNORECASE)
    trimmed = re.sub(r"\s*```$", "", trimmed).strip()
    try:
        parsed = json.loads(trimmed)
    except json.JSONDecodeError:
        return []
    items = parsed.get("habits") if isinstance(parsed, dict) else None
    if not isinstance(items, list):
        return []
    out: list[tuple[str, str]] = []
    for item in items[:2]:
        if not isinstance(item, dict):
            continue
        dimension = item.get("dimension")
        value = item.get("value")
        if (
            isinstance(dimension, str)
            and dimension in _DIMENSIONS
            and isinstance(value, str)
            and value.strip()
        ):
            out.append((dimension, value.strip()))
    return out


def learn_from_conversation(user_message: str, assistant_response: str, *, complete, commit_guard=nullcontext, source_turn_id="", should_stop=lambda: False, raise_on_error=False) -> int:
    """用注入的模型归纳偏好；默认记录失败并返回 0，后台服务可请求保留异常。

    弱信号：每次只 +1，要两次独立命中才生效。设计为后台线程调用。
    """
    destination = _store_path()
    try:
        if should_stop() or not is_enabled() or _store_path() != destination:
            return 0
        if len(str(user_message or "").strip()) < 8:
            return 0
        if source_turn_id and 'llm' in load_store(path=destination).get('learningReceipts', {}).get(source_turn_id, []):
            return 0
        from personai.metrics.usage import usage_source

        with usage_source("memory"):
            raw = complete(
                [
                    {"role": "system", "content": _habit_extraction_prompt()},
                    {
                        "role": "user",
                        "content": (
                            "用户最新消息：\n" + str(user_message) + "\n\n"
                            "助手回复：\n" + str(assistant_response or "") + "\n\n"
                            "这轮里用户展现了什么互动偏好？没有就返回空数组。"
                        ),
                    },
                ],
                timeout=20.0, retries=0, should_stop=should_stop,
            )
    except Exception as e:  # noqa: BLE001
        _log.warning("习惯抽取失败，跳过（%s）", type(e).__name__)
        if raise_on_error:
            raise
        return 0

    if should_stop():
        return 0
    candidates = _parse_habits(raw)
    if not candidates and not source_turn_id:
        return 0

    with commit_guard(), _save_lock:
        if should_stop() or not is_enabled() or _store_path() != destination:
            return 0
        store = load_store(path=destination)
        receipts = store.setdefault('learningReceipts', {})
        if source_turn_id:
            done = receipts.setdefault(source_turn_id, [])
            if 'llm' in done:
                return 0
            done.append('llm')
        written = 0
        for dimension, value in candidates:
            if reinforce(store, dimension, value, source="llm"):
                written += 1
        if written or source_turn_id:
            atomic_write_json(destination, store)
    return written


def observe_turn(
    user_message: str,
    assistant_response: str,
    *,
    complete,
    commit_guard=nullcontext,
    source_turn_id="",
    via_voice: bool = False,
    should_stop=lambda: False,
) -> tuple[str, ...]:
    """依次运行独立学习步骤，返回失败种类供服务诊断。

    规则层先行（不依赖 provider），LLM 层最后——与 memory 的
    capture_urls_from_message → extract_from_conversation 同序。
    """
    if should_stop() or not is_enabled():
        return ()
    failures = []
    try:
        learn_from_feedback(user_message, should_stop=should_stop, commit_guard=commit_guard, source_turn_id=source_turn_id)
    except Exception as e:  # noqa: BLE001
        failures.append(type(e).__name__)
        _log.warning(f"反馈规则学习失败: {e}")
    try:
        record_turn(user_message, via_voice=via_voice, should_stop=should_stop, commit_guard=commit_guard, source_turn_id=source_turn_id)
    except Exception as e:  # noqa: BLE001
        failures.append(type(e).__name__)
        _log.warning(f"习惯统计失败: {e}")
    try:
        if not should_stop():
            learn_from_conversation(user_message, assistant_response, should_stop=should_stop,
                complete=complete, commit_guard=commit_guard, source_turn_id=source_turn_id, raise_on_error=True)
    except Exception as e:  # noqa: BLE001
        failures.append(type(e).__name__)
        _log.warning(f"习惯归纳失败: {e}")
    return tuple(failures)


# ── 注入 ──

def build_habits_section() -> str:
    """渲染成 system 提示词段。无生效习惯时返回空串。

    只输出 active 的条目——证据不够的还在观察期，不该影响回复。
    """
    try:
        if not is_enabled():
            return ""
        store = load_store()
    except Exception as e:  # noqa: BLE001
        _log.warning(f"读取失败，跳过注入: {e}")
        return ""

    habits = store.get("habits", {})
    # phrase_style 是「场景→句式」规律，不是行为指令，注入格式区分开：
    # 指令式习惯（回复要简短）照旧；句式习惯（惊叹时用『我嘞个』）单列，
    # 并说明可自然使用但不必硬套。
    style_lines = []
    normal_lines = []
    for key, item in sorted(
        habits.items(),
        key=lambda kv: -int(kv[1].get("evidence", 1) or 1),
    ):
        if not item.get("active") or not item.get("value"):
            continue
        line = f"- {_DIMENSIONS.get(key, key)}：{item.get('value')}"
        if key == "phrase_style":
            style_lines.append(f"  {item.get('value')}")
        else:
            normal_lines.append(line)
    if not normal_lines and not style_lines:
        return ""
    parts = []
    if normal_lines:
        parts.append(
            "[和用户说话的习惯]（从过往对话里学到的互动偏好；"
            "用户当前明确要求与此冲突时，以当前为准）\n" + "\n".join(normal_lines)
        )
    if style_lines:
        parts.append(
            "[用户惯用句式]（用户自己常说的话，聊得来时可以自然地用，"
            "但别生硬堆砌）\n" + "\n".join(style_lines)
        )
    return "\n\n".join(parts)


# ── 管理 ──

def list_entries() -> list[dict]:
    """铺平成可展示/可删除的条目，供设置页用。按证据数降序。"""
    store = load_store()
    habits = store.get("habits", {})
    out: list[dict] = []
    for key, item in sorted(
        habits.items(), key=lambda kv: -int(kv[1].get("evidence", 1) or 1)
    ):
        evidence = int(item.get("evidence", 1) or 1)
        state = "生效中" if item.get("active") else f"观察中（还差 {max(0, ACTIVATE_THRESHOLD - evidence)} 次）"
        source = {
            "user_feedback": "你说过",
            "statistical": "统计得出",
            "llm": "对话归纳",
        }.get(str(item.get("source")), str(item.get("source") or ""))
        out.append(
            {
                "key": key,
                "title": _DIMENSIONS.get(key, key),
                "detail": f"{item.get('value')}  · {state} · {source} · 证据 {evidence}",
                "active": bool(item.get("active")),
            }
        )
    return out


def delete_entry(key: str) -> bool:
    """删掉一条习惯。返回是否删掉。"""
    with _save_lock:
        store = load_store()
        habits = store.get("habits", {})
        if key not in habits:
            return False
        del habits[key]
        atomic_write_json(_store_path(), store)
    return True


def clear_all() -> None:
    """清空习惯与统计。"""
    save_store(_empty_store())


def habit_counts() -> dict:
    """给 UI 标题用：生效数 / 观察中 / 总数 / 已观察轮数。"""
    store = load_store()
    habits = store.get("habits", {})
    active = sum(1 for item in habits.values() if item.get("active"))
    return {
        "active": active,
        "pending": len(habits) - active,
        "total": len(habits),
        "turns": int(store.get("signals", {}).get("msgCount", 0) or 0),
    }
