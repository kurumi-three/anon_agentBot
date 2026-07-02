"""长期记忆系统（领域无关）。

桌宠区别于普通聊天框的第二根支柱：跨会话记住用户。感知（context_provider）
让助手知道「你此刻在做什么」，记忆让它知道「你是谁、之前聊过什么」。

存储：`.personai/memory/long-term.json`，与 Electron 原型同构（同一份文件两边能读）。
结构按记忆类型分桶：
  - user_preferences  用户偏好（跨模式，如主用引擎、编码风格）—— dict[key] -> {value,...}
  - project_context   项目上下文（work，如引擎版本、架构）—— dict[key] -> {value,...}
  - knowledge_base    技术问答沉淀（work）—— list[{question, solution, occurrences}]
  - life_habits       生活习惯（companion）—— dict[key] -> {value,...}
  - emotion_states    情绪记录（companion，追加式，留最近 30）—— list[{state, note?, timestamp}]
  - important_dates   重要日期（companion）—— dict[key] -> {date, note?}

抽取：每轮对话结束后用轻量 LLM（complete_chat 非流式）从「用户消息+助手回复」里
抽结构化事实，静默失败、绝不阻塞对话。规则化抽取作为兜底并存。

注入：按当前模式选相关桶渲染成 system 提示词段，叠进 build_system_prompt。

移植并精简自原型 lib/memory-system.ts（去掉了重要性评分/时间衰减检索那套，
先把「记 + 取 + 注入」跑通；后续要做自动遗忘再加）。
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from typing import Any, Optional

from .config import get_personai_dir
from .provider_client import complete_chat

from .log import get_logger

_log = get_logger("memory")

# 一轮对话最多抽取的记忆条数（防止 LLM 一次塞太多）
MAX_EXTRACT_PER_TURN = 3
# 短于此长度的用户消息不触发 LLM 抽取，省成本
MIN_EXTRACT_LEN = 10
# 注入提示词时每类记忆最多列几条
MAX_INJECT_PER_BUCKET = 6

_VALID_TYPES = {
    "user_preference",
    "project_context",
    "knowledge",
    "life_habit",
    "emotion_state",
    "important_date",
}

_save_lock = threading.Lock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _memory_path() -> "Any":
    return get_personai_dir() / "memory" / "long-term.json"


def _empty_memory() -> dict:
    return {
        "userPreferences": {},
        "projectContext": {},
        "knowledgeBase": [],
        "lifeHabits": {},
        "emotionStates": [],
        "importantDates": {},
    }


def _normalize(data: Any) -> dict:
    """把读到的旧版/缺字段记忆补全到当前结构。"""
    base = _empty_memory()
    if isinstance(data, dict):
        for k in base:
            v = data.get(k)
            if isinstance(v, type(base[k])):
                base[k] = v
    return base


def load_memory() -> dict:
    """读 long-term.json；缺失/损坏都返回空结构。"""
    path = _memory_path()
    try:
        raw = path.read_text("utf-8")
        return _normalize(json.loads(raw))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return _empty_memory()


def save_memory(mem: dict) -> None:
    """原子性写回（先写临时文件再替换），加锁防后台抽取线程并发写坏。"""
    path = _memory_path()
    with _save_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(mem, ensure_ascii=False, indent=2), "utf-8")
        tmp.replace(path)


# ---------- 写入 ----------

def remember(
    mem: dict,
    mem_type: str,
    key: str,
    value: Any,
    *,
    confidence: float = 0.8,
    source: str = "extracted",
) -> bool:
    """把一条记忆并入 mem（就地修改）。返回是否真的写入/更新了。

    覆盖策略：已存在时，只有新条目 confidence 更高、或同分但来源更可信
    （user_stated > 其它）才覆盖，避免低质抽取覆盖用户明说的事实。
    """
    if mem_type not in _VALID_TYPES or not key:
        return False

    ts = _now_iso()
    entry = {"value": value, "confidence": confidence, "source": source, "timestamp": ts}

    if mem_type in ("user_preference", "project_context", "life_habit"):
        bucket_name = {
            "user_preference": "userPreferences",
            "project_context": "projectContext",
            "life_habit": "lifeHabits",
        }[mem_type]
        bucket = mem.setdefault(bucket_name, {})
        existing = bucket.get(key)
        if existing and not _should_overwrite(existing, entry):
            return False
        bucket[key] = entry
        return True

    if mem_type == "knowledge":
        kb = mem.setdefault("knowledgeBase", [])
        if isinstance(value, dict):
            question = str(value.get("question", key))
            solution = str(value.get("solution", ""))
        else:
            question, solution = key, str(value)
        for item in kb:
            if _similar_question(item.get("question", ""), question):
                item["occurrences"] = item.get("occurrences", 1) + 1
                if solution and solution not in item.get("solution", ""):
                    item["solution"] = f"{item.get('solution', '')}; {solution}".strip("; ")
                return True
        kb.append({"question": question, "solution": solution, "occurrences": 1})
        return True

    if mem_type == "emotion_state":
        states = mem.setdefault("emotionStates", [])
        note = key if key and key != "state" else None
        states.append({"state": str(value), "note": note, "timestamp": ts})
        del states[:-30]  # 只留最近 30 条
        return True

    if mem_type == "important_date":
        dates = mem.setdefault("importantDates", {})
        if isinstance(value, dict):
            date = str(value.get("date", "")).strip()
            note = value.get("note")
        else:
            date, note = str(value).strip(), None
        if not date:
            return False
        dates[key] = {"date": date, "note": note}
        return True

    return False


def _should_overwrite(existing: dict, incoming: dict) -> bool:
    ec = float(existing.get("confidence", 0))
    ic = float(incoming.get("confidence", 0))
    if ic > ec:
        return True
    if ic == ec and incoming.get("source") == "user_stated" and existing.get("source") != "user_stated":
        return True
    return False


def _similar_question(q1: str, q2: str) -> bool:
    """粗粒度相似：共同 token 占较短者比例 >= 0.6。

    中文按**单字**切（整段中文当一个词会导致只差一个字就不匹配，无法去重）；
    英文按词切（≥2 字母）。两者合成 token 集合算重叠。
    """
    def tokens(s: str) -> set[str]:
        s = s.lower()
        eng = [w for w in re.findall(r"[a-z]+", s) if len(w) >= 2]
        cjk = re.findall(r"[一-龥]", s)
        return set(eng) | set(cjk)

    t1, t2 = tokens(q1), tokens(q2)
    if not t1 or not t2:
        return False
    common = t1 & t2
    return len(common) / min(len(t1), len(t2)) >= 0.6


# ---------- LLM 抽取 ----------

def _extraction_system_prompt(mode: str) -> str:
    if mode == "companion":
        allowed = '"user_preference" | "life_habit" | "important_date" | "emotion_state"'
        examples = (
            "用户：我一般晚上 9 点到凌晨 2 点工作\n"
            '→ { "type": "life_habit", "key": "work_time", "value": "晚上 9 点到凌晨 2 点", "confidence": 0.9 }\n\n'
            "用户：我下周一要交项目\n"
            '→ { "type": "important_date", "key": "project_deadline", "value": { "date": "MM-DD", "note": "项目交付" }, "confidence": 0.9 }\n\n'
            "用户：最近一直很焦虑，压力好大\n"
            '→ { "type": "emotion_state", "key": "recent_stress", "value": "焦虑、压力大", "confidence": 0.8 }'
        )
        knowledge_rule = ""
    else:
        allowed = '"user_preference" | "project_context" | "knowledge"'
        examples = (
            "用户：我主要用 Unity 2022.3 开发\n"
            '→ { "type": "user_preference", "key": "primary_tool", "value": "Unity", "confidence": 0.9 }\n'
            '→ { "type": "project_context", "key": "tool_version", "value": "Unity 2022.3", "confidence": 1.0 }\n\n'
            "用户：我们项目用的是 ECS 架构\n"
            '→ { "type": "project_context", "key": "architecture", "value": "ECS", "confidence": 0.9 }\n\n'
            "用户：我喜欢 async/await 而不是回调\n"
            '→ { "type": "user_preference", "key": "coding_style", "value": "prefer async/await", "confidence": 0.9 }'
        )
        knowledge_rule = (
            "- knowledge 用于记录技术问题和解决方案，value 必须是 "
            '{ "question": string, "solution": string }。\n'
        )

    return (
        "你是记忆抽取器。只输出 JSON，不要任何说明文字、markdown 代码块或前后注释。\n\n"
        "Schema：\n"
        "{\n"
        '  "memories": [\n'
        f'    {{ "type": {allowed}, "key": "<短英文 snake_case 键名>", '
        '"value": <字符串或对象>, "confidence": <0-1 数字> }\n'
        "  ]\n"
        "}\n\n"
        "抽取规则：\n"
        "- 只抽取用户主动陈述的、值得长期记住的事实（用户说\"我喜欢 X\"\"我每天 Y\"\"我下周 Z\"），"
        "不要从助手回复里抽，不要抽临时/情绪化/寒暄内容。\n"
        "- 这是通用助手，不要假设任何特定领域；按用户实际说的领域记。\n"
        "- important_date 的 value 必须是 { date: \"YYYY-MM-DD\" 或 \"MM-DD\", note?: string }。\n"
        f"{knowledge_rule}"
        "- confidence ≥ 0.7 才输出，低于此不要输出。\n"
        f"- 一轮最多 {MAX_EXTRACT_PER_TURN} 条。没有就返回 {{ \"memories\": [] }}。\n\n"
        "示例：\n" + examples
    )


def _parse_extraction(raw: str) -> list[dict]:
    trimmed = raw.strip()
    trimmed = re.sub(r"^```(?:json)?\s*", "", trimmed, flags=re.IGNORECASE)
    trimmed = re.sub(r"\s*```$", "", trimmed).strip()
    try:
        parsed = json.loads(trimmed)
    except json.JSONDecodeError:
        return []
    memories = parsed.get("memories") if isinstance(parsed, dict) else None
    if not isinstance(memories, list):
        return []

    out: list[dict] = []
    for m in memories[:MAX_EXTRACT_PER_TURN]:
        if (
            isinstance(m, dict)
            and isinstance(m.get("type"), str)
            and m["type"] in _VALID_TYPES
            and isinstance(m.get("key"), str)
            and m["key"]
            and m.get("value") is not None
            and isinstance(m.get("confidence"), (int, float))
            and m["confidence"] >= 0.7
        ):
            out.append(
                {
                    "type": m["type"],
                    "key": m["key"],
                    "value": m["value"],
                    "confidence": float(m["confidence"]),
                }
            )
    return out


def extract_from_conversation(user_message: str, assistant_response: str, mode: str) -> int:
    """从一轮对话抽取记忆并持久化。返回写入条数。任何异常都吞掉返回 0。

    设计为在对话完成后的后台线程里调用——不阻塞 UI，失败也不影响对话。
    """
    try:
        if not is_auto_memory_enabled():
            return 0
        if len((user_message or "").strip()) < MIN_EXTRACT_LEN:
            return 0
        system = _extraction_system_prompt(mode)
        user = (
            "用户最新消息：\n" + user_message + "\n\n"
            "助手回复：\n" + (assistant_response or "") + "\n\n"
            "请抽取本轮值得长期记住的事实，按 schema 返回。没有就返回空数组。"
        )
        # 抽取走 default 模式解析，避免和对话本身抢同一份温度/模型语义；
        # 实际仍复用同一份 provider 配置。
        raw = complete_chat(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            mode="default",
            timeout=20.0,
        )
    except Exception as e:  # noqa: BLE001
        _log.warning(f"LLM 抽取失败，跳过: {e}")
        return 0

    candidates = _parse_extraction(raw)
    if not candidates:
        return 0

    mem = load_memory()
    written = 0
    for c in candidates:
        if remember(
            mem, c["type"], c["key"], c["value"],
            confidence=c["confidence"], source="extracted",
        ):
            written += 1
    if written:
        save_memory(mem)
    return written


# ---------- 注入 ----------

def build_memory_section(mode: str = "default") -> str:
    """按模式渲染长期记忆为 system 提示词段。无记忆时返回空串。

    work：偏好 + 项目上下文 + 技术沉淀。
    companion：偏好 + 生活习惯 + 最近情绪 + 重要日期。
    default：偏好（两边都有用的最小集）。
    """
    try:
        mem = load_memory()
    except Exception as e:  # noqa: BLE001
        _log.warning(f"读取失败，跳过注入: {e}")
        return ""

    include_work = mode != "companion"
    include_companion = mode != "work"
    parts: list[str] = []

    prefs = mem.get("userPreferences", {})
    pref_lines = _kv_lines(prefs)
    if pref_lines:
        parts.append("用户偏好：\n" + "\n".join(pref_lines))

    if include_work:
        proj_lines = _kv_lines(mem.get("projectContext", {}))
        if proj_lines:
            parts.append("项目上下文：\n" + "\n".join(proj_lines))

        kb = mem.get("knowledgeBase", [])
        kb_lines = [
            f"- {item.get('question', '')}：{item.get('solution', '')}"
            for item in kb[:MAX_INJECT_PER_BUCKET]
            if item.get("question")
        ]
        if kb_lines:
            parts.append("过往技术沉淀：\n" + "\n".join(kb_lines))

    if include_companion:
        habit_lines = _kv_lines(mem.get("lifeHabits", {}))
        if habit_lines:
            parts.append("生活习惯：\n" + "\n".join(habit_lines))

        states = mem.get("emotionStates", [])
        if states:
            recent = states[-3:]
            emo_lines = [
                f"- {s.get('state', '')}（{str(s.get('timestamp', ''))[:10]}）"
                for s in recent
                if s.get("state")
            ]
            if emo_lines:
                parts.append("最近情绪：\n" + "\n".join(emo_lines))

        dates = mem.get("importantDates", {})
        date_lines = []
        for k, v in list(dates.items())[:MAX_INJECT_PER_BUCKET]:
            if isinstance(v, dict) and v.get("date"):
                note = f"（{v['note']}）" if v.get("note") else ""
                date_lines.append(f"- {k}：{v['date']}{note}")
        if date_lines:
            parts.append("重要日期：\n" + "\n".join(date_lines))

    if not parts:
        return ""

    header = (
        "[关于用户的长期记忆]（来自过往对话的自动沉淀，作为了解用户的背景；"
        "如与用户当前所说冲突，以当前为准）"
    )
    return header + "\n\n" + "\n\n".join(parts)


def _kv_lines(bucket: dict) -> list[str]:
    lines = []
    for k, v in list(bucket.items())[:MAX_INJECT_PER_BUCKET]:
        if isinstance(v, dict) and v.get("value") is not None:
            lines.append(f"- {k}：{v['value']}")
    return lines


# ---------- 管理 ----------

# 桶元数据：中文名 + 是 dict 还是 list。给管理 UI 统一展开/删除用。
_BUCKET_META = [
    ("userPreferences", "用户偏好", "dict"),
    ("projectContext", "项目上下文", "dict"),
    ("knowledgeBase", "技术沉淀", "list"),
    ("lifeHabits", "生活习惯", "dict"),
    ("emotionStates", "情绪记录", "list"),
    ("importantDates", "重要日期", "dict"),
]


def _stringify_value(bucket: str, item: Any) -> str:
    """把一条记忆的值渲染成给人看的一行文本。"""
    if bucket == "knowledgeBase" and isinstance(item, dict):
        q = item.get("question", "")
        s = item.get("solution", "")
        occ = item.get("occurrences", 1)
        tail = f"（出现 {occ} 次）" if occ and occ > 1 else ""
        return f"{q} → {s}{tail}" if s else f"{q}{tail}"
    if bucket == "emotionStates" and isinstance(item, dict):
        note = f"：{item['note']}" if item.get("note") else ""
        ts = str(item.get("timestamp", ""))[:10]
        return f"{item.get('state', '')}{note}（{ts}）"
    if bucket == "importantDates" and isinstance(item, dict):
        note = f"（{item['note']}）" if item.get("note") else ""
        return f"{item.get('date', '')}{note}"
    # 普通 dict 桶：{value, confidence, source, timestamp}
    if isinstance(item, dict) and "value" in item:
        src = item.get("source", "")
        conf = item.get("confidence", "")
        meta = f"  · {src} {conf}" if src else ""
        return f"{item['value']}{meta}"
    return str(item)


def list_entries() -> list[dict]:
    """把所有记忆铺平成可展示/可删除的条目列表，供管理 UI 用。

    每条含稳定删除句柄：dict 桶用 key，list 桶用 index（删除即时重载，不缓存索引）。
    返回顺序与 _BUCKET_META 一致。
    """
    mem = load_memory()
    out: list[dict] = []
    for bucket, label, kind in _BUCKET_META:
        data = mem.get(bucket)
        if kind == "dict" and isinstance(data, dict):
            for key, item in data.items():
                out.append(
                    {
                        "bucket": bucket,
                        "type_label": label,
                        "kind": "dict",
                        "key": key,
                        "index": None,
                        "title": key,
                        "detail": _stringify_value(bucket, item),
                    }
                )
        elif kind == "list" and isinstance(data, list):
            for i, item in enumerate(data):
                title = ""
                if bucket == "knowledgeBase" and isinstance(item, dict):
                    title = item.get("question", "")
                elif bucket == "emotionStates" and isinstance(item, dict):
                    title = item.get("state", "")
                out.append(
                    {
                        "bucket": bucket,
                        "type_label": label,
                        "kind": "list",
                        "key": None,
                        "index": i,
                        "title": title or f"#{i + 1}",
                        "detail": _stringify_value(bucket, item),
                    }
                )
    return out


def delete_entry(bucket: str, *, key: Optional[str] = None, index: Optional[int] = None) -> bool:
    """删除一条记忆。dict 桶给 key，list 桶给 index。返回是否删掉。"""
    valid_buckets = {b for b, _, _ in _BUCKET_META}
    if bucket not in valid_buckets:
        return False
    mem = load_memory()
    data = mem.get(bucket)
    if isinstance(data, dict) and key is not None:
        if key in data:
            del data[key]
            save_memory(mem)
            return True
        return False
    if isinstance(data, list) and index is not None:
        if 0 <= index < len(data):
            del data[index]
            save_memory(mem)
            return True
        return False
    return False


def memory_counts() -> dict:
    """各桶条数 + 总数，给 UI 标题统计用。"""
    mem = load_memory()
    counts = {}
    total = 0
    for bucket, _, kind in _BUCKET_META:
        data = mem.get(bucket)
        n = len(data) if isinstance(data, (dict, list)) else 0
        counts[bucket] = n
        total += n
    counts["total"] = total
    return counts


def clear_all_memories() -> None:
    save_memory(_empty_memory())


# ---------- 讨论/委派结论回流 ----------
# 单条结论摘要存进 knowledgeBase 时的长度上限（太长截断，注入时也才不会爆 token）。
MAX_CONCLUSION_LEN = 600


def remember_conclusion(topic: str, conclusion: str, *, source: str = "discussion") -> bool:
    """把一场多 AI 讨论/委派的结论沉进长期记忆（knowledgeBase 桶）。

    topic 当 question、conclusion 当 solution，复用 remember() 的去重逻辑：
    同主题再次讨论会累加 occurrences 而非重复存。这是**用户显式动作**触发
    （讨论窗的「存入记忆」按钮），不受自动记忆开关影响。

    返回是否写入。topic/conclusion 任一为空则不写。
    """
    topic = (topic or "").strip()
    conclusion = (conclusion or "").strip()
    if not topic or not conclusion:
        return False
    if len(conclusion) > MAX_CONCLUSION_LEN:
        conclusion = conclusion[:MAX_CONCLUSION_LEN].rstrip() + "…"

    mem = load_memory()
    written = remember(
        mem,
        "knowledge",
        topic,
        {"question": topic, "solution": conclusion},
        confidence=1.0,           # 用户显式保存，最高可信
        source="user_stated",
    )
    if written:
        save_memory(mem)
    return written


# ---------- 自动记忆开关 ----------
# 存在 app-config.json 的 autoMemoryEnabled（默认开）。读写都 merge，不动其它键。

def _app_config_path() -> "Any":
    return get_personai_dir() / "app-config.json"


def is_auto_memory_enabled() -> bool:
    """自动抽取记忆是否开启。缺省/读不到都视为开启。"""
    try:
        data = json.loads(_app_config_path().read_text("utf-8"))
        if isinstance(data, dict) and "autoMemoryEnabled" in data:
            return bool(data["autoMemoryEnabled"])
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return True


def set_auto_memory_enabled(enabled: bool) -> None:
    """开/关自动记忆，merge 写回 app-config.json（不动其它配置）。"""
    path = _app_config_path()
    with _save_lock:
        try:
            data = json.loads(path.read_text("utf-8"))
            if not isinstance(data, dict):
                data = {}
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            data = {}
        data["autoMemoryEnabled"] = bool(enabled)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
        tmp.replace(path)
