"""长期记忆系统（领域无关）。

桌宠区别于普通聊天框的第二根支柱：跨会话记住用户。感知（context_provider）
让助手知道「你此刻在做什么」，记忆让它知道「你是谁、之前聊过什么」。

存储：`.personai/memory/long-term.json`，与 Electron 原型同构（同一份文件两边能读）。
结构按记忆类型分桶：
  - user_preferences  用户偏好（如主用引擎、编码风格）—— dict[key] -> {value,...}
  - project_context   项目上下文—— **按工作区隔离**：
        dict[workspaceId | "_global"] -> dict[key] -> {value,...}
        旧版扁平 dict[key]->entry 读入时自动迁到 _global
  - knowledge_base    技术问答沉淀—— list[{question, solution, occurrences}]
  - life_habits       生活习惯—— dict[key] -> {value,...}
  - emotion_states    情绪记录（追加式，留最近 30）—— list[{state, note?, timestamp}]
  - important_dates   重要日期—— dict[key] -> {date, note?}

抽取：每轮对话结束后用轻量 LLM（complete_chat 非流式）从「用户消息+助手回复」里
抽结构化事实，静默失败、绝不阻塞对话。规则化抽取作为兜底并存。

注入：统一渲染所有相关记忆桶成 system 提示词段，叠进 build_system_prompt。
项目上下文仍只展开全局与当前活跃项目，避免不同工作区互相串扰。

移植并精简自原型 lib/memory-system.ts（去掉了重要性评分/时间衰减检索那套，
先把「记 + 取 + 注入」跑通；后续要做自动遗忘再加）。
"""
from __future__ import annotations

from personai.common.storage import serialized_app_config

import json
from contextlib import contextmanager
from contextvars import ContextVar
from personai.common.storage import read_json
import re
import threading
from datetime import datetime, timezone
from typing import Any, Optional

from personai.config import atomic_write_json, get_personai_dir, load_json_guarded
from personai.providers.model_service import get_model_service

from personai.common.log import get_logger

_log = get_logger("memory")

# 一轮对话最多抽取的记忆条数（防止 LLM 一次塞太多）
MAX_EXTRACT_PER_TURN = 3
# 短于此长度的用户消息不触发 LLM 抽取，省成本
MIN_EXTRACT_LEN = 10
# 注入提示词时每类记忆最多列几条
MAX_INJECT_PER_BUCKET = 6
# knowledgeBase 容量上限:网址自动捕获在持续喂它,不设闸会只增不减——
# 文件线性膨胀、相似度去重逐条扫描线性变慢。淘汰低频旧条目即可,
# 注入排序本来就偏向高频+新,被淘汰的都是再没提过的一次性内容。
MAX_KB_ENTRIES = 200
# knowledgeBase 注入策略:出现这么多次以上视为「常用」,无条件注入;
# 低于此的只在与本轮问题相关时才注入。原先一律注入前 N 条,靠「一次性
# 链接会被高频条目挤沉底」兜底——但条目总数少于 N 时根本没有底可沉,
# 结果就是随口贴过一次的网址永远挂在提示词里。
KB_ALWAYS_INJECT_OCCURRENCES = 3
# 到处都出现、不携带任何区分度的段落,不参与相关性判定
_RELEVANCE_STOPWORDS = frozenset(
    {"http", "https", "www", "com", "cn", "net", "org", "html", "htm", "php", "index"}
)

_VALID_TYPES = {
    "user_preference",
    "project_context",
    "knowledge",
    "life_habit",
    "emotion_state",
    "important_date",
}

# 无活跃工作区时 project_context 落此 scope；旧扁平数据迁移目标
GLOBAL_PROJECT_SCOPE = "_global"
# list_entries / delete 用的复合 key 分隔符
_SCOPE_KEY_SEP = "::"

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


def _is_memory_entry(obj: Any) -> bool:
    """一条 dict 桶记忆：含 value 字段（与「scope → 多条 entry」区分）。"""
    return isinstance(obj, dict) and "value" in obj


def _migrate_project_context(bucket: Any) -> dict:
    """扁平 projectContext → {scope: {key: entry}}；已是嵌套则规范化。"""
    if not isinstance(bucket, dict) or not bucket:
        return {}
    values = list(bucket.values())
    # 旧版：顶层直接是 entry
    if all(_is_memory_entry(v) for v in values):
        return {GLOBAL_PROJECT_SCOPE: dict(bucket)}
    out: dict = {}
    for scope, facts in bucket.items():
        scope_id = str(scope) if scope else GLOBAL_PROJECT_SCOPE
        if _is_memory_entry(facts):
            out.setdefault(GLOBAL_PROJECT_SCOPE, {})[scope_id] = facts
            continue
        if not isinstance(facts, dict):
            continue
        cleaned = {k: v for k, v in facts.items() if _is_memory_entry(v)}
        if cleaned:
            out[scope_id] = cleaned
    return out


_project_scope = ContextVar('fact_project_scope', default=None)


@contextmanager
def project_scope(scope):
    token = _project_scope.set(str(scope or GLOBAL_PROJECT_SCOPE))
    try:
        yield
    finally:
        _project_scope.reset(token)


def _active_project_scope() -> str:
    """Use the originating session when bound; desktop configuration otherwise."""
    bound = _project_scope.get()
    if bound is not None:
        return bound
    try:
        from personai.workspace import workspaces

        active = workspaces.get_active()
        if isinstance(active, dict) and active.get("id"):
            return str(active["id"])
    except Exception as e:  # noqa: BLE001
        _log.debug(f"读取活跃工作区失败，用全局 scope: {e}")
    return GLOBAL_PROJECT_SCOPE


def _workspace_label(scope_id: str) -> str:
    if scope_id == GLOBAL_PROJECT_SCOPE:
        return "全局"
    try:
        from personai.workspace import workspaces

        for w in workspaces.list_workspaces():
            if w.get("id") == scope_id:
                return str(w.get("name") or scope_id)
    except Exception:  # noqa: BLE001
        pass
    return scope_id


def _project_facts_for_inject(mem: dict) -> dict:
    """合并 _global + 当前活跃项目（同 key 时项目覆盖全局）。"""
    scopes = _migrate_project_context(mem.get("projectContext", {}))
    merged: dict = {}
    global_facts = scopes.get(GLOBAL_PROJECT_SCOPE) or {}
    if isinstance(global_facts, dict):
        merged.update(global_facts)
    scope = _active_project_scope()
    if scope != GLOBAL_PROJECT_SCOPE:
        local = scopes.get(scope) or {}
        if isinstance(local, dict):
            merged.update(local)
    return merged


def _normalize(data: Any) -> dict:
    """把读到的旧版/缺字段记忆补全到当前结构。"""
    base = _empty_memory()
    if isinstance(data, dict):
        for k in base:
            v = data.get(k)
            if isinstance(v, type(base[k])):
                base[k] = v
    base["projectContext"] = _migrate_project_context(base.get("projectContext", {}))
    return base


def load_memory() -> dict:
    """读 long-term.json；缺失返回空结构,损坏隔离现场后返回空结构。

    长期记忆是不可再生数据:损坏文件留在原地会被每次读取静默清零、
    下次抽取直接覆盖——隔离成 .corrupt-* 至少给用户留了救回的机会。
    """
    data = load_json_guarded(_memory_path(), None)
    return _normalize(data) if data is not None else _empty_memory()


def save_memory(mem: dict) -> None:
    """原子性写回（先写临时文件再替换），加锁防后台抽取线程并发写坏。"""
    with _save_lock:
        atomic_write_json(_memory_path(), mem)


def remember_fact(
    mem_type: str,
    key: str,
    value: Any,
    *,
    confidence: float = 0.95,
    source: str = "user_stated",
) -> bool:
    """线程安全地写入单条记忆:整个 load→remember→save 都在锁内。

    给「用户明说要记住」的路径用(save_memory 工具/UI 直写)。默认
    confidence 0.95 + source=user_stated:用户亲口交代的事实,不该被
    日后置信度较低的自动抽取覆盖(见 _should_overwrite)。
    """
    with _save_lock:
        mem = load_memory()
        changed = remember(
            mem, mem_type, key, value, confidence=confidence, source=source
        )
        if changed:
            atomic_write_json(_memory_path(), mem)
    return changed


def search_memory(query: str, *, limit: int = 8) -> list[str]:
    """按关键词跨桶搜记忆,返回可读行。给 recall_memory 工具用。

    注入只带每桶最近若干条,老记忆(半年前说过的网站/习惯)靠它找回来。
    多词按命中数排序;宁可多召回,模型自己会挑。
    """
    q = str(query or "").strip().lower()
    if not q:
        return []
    terms = [t for t in re.split(r"[\s,，、;；]+", q) if t] or [q]
    hits: list[tuple[int, str]] = []
    for row in list_entries():
        hay = f"{row.get('title') or ''} {row.get('detail') or ''}".lower()
        score = sum(1 for t in terms if t in hay)
        if score:
            head = f"{row.get('type_label', '')} · {row.get('title', '')}"
            hits.append((score, f"- [{head}] {row.get('detail', '')}"))
    hits.sort(key=lambda p: -p[0])
    return [line for _score, line in hits[:limit]]


# ---------- 网址自动捕获(规则层,不依赖 LLM) ----------

_URL_RE = re.compile(r"https?://[^\s　<>\"'（）()【】\[\],，;；]+", re.IGNORECASE)
# 明显不值得长期记的宿主:本机/内网调试地址、占位示例域
_SKIP_URL_HOSTS = ("localhost", "127.0.0.1", "0.0.0.0", "example.com", "example.org")
MAX_URLS_PER_MESSAGE = 3
_URL_TRAIL_PUNCT = "。．.!！?？、】)）〉>》'\"，,;；:："


def _url_context(text: str, url: str) -> str:
    """取网址前面最多 24 个字作描述(「查文档用的 → https://…」)。"""
    idx = text.find(url)
    if idx <= 0:
        return ""
    ctx = re.sub(r"\s+", " ", text[:idx]).strip().strip("：:，,。 ")
    return ctx[-24:] if ctx else ""


def capture_urls_from_message(text: str) -> int:
    """从用户消息里机械捕获网址进 knowledgeBase。返回处理条数。

    用户贴出网址本身就是「这是我在用的东西」的信号,不该再要求补一句
    「记住」。规则捕获不走 LLM:provider 挂掉/抽取漏掉都不影响。
    重要性交给注入排序去筛——同一网址再次出现 occurrences +1,常用站
    自然浮进注入窗口,一次性链接沉底。一条消息链接过多视为粘贴
    日志/清单,整条跳过。
    """
    from urllib.parse import urlparse

    value = str(text or "")
    urls: list[str] = []
    for raw in _URL_RE.findall(value):
        url = raw.rstrip(_URL_TRAIL_PUNCT)
        try:
            host = urlparse(url).hostname or ""
        except ValueError:
            continue
        if not host or any(skip in host for skip in _SKIP_URL_HOSTS):
            continue
        if url not in urls:
            urls.append(url)
    if not urls or len(urls) > MAX_URLS_PER_MESSAGE:
        return 0

    saved = 0
    with _save_lock:
        mem = load_memory()
        kb = mem.setdefault("knowledgeBase", [])
        for url in urls:
            existing = next(
                (i for i in kb if url in str(i.get("solution", ""))), None
            )
            if existing is not None:
                existing["occurrences"] = int(existing.get("occurrences", 1)) + 1
                saved += 1
                continue
            host = urlparse(url).hostname or url
            context = _url_context(value, url)
            label = f"用户提到的网站：{host}"
            if context:
                label += f"（{context}）"
            kb.append({"question": label, "solution": url, "occurrences": 1})
            saved += 1
        if saved:
            _evict_knowledge(kb)
            atomic_write_json(_memory_path(), mem)
    return saved


# ---------- 写入 ----------

def _evict_knowledge(kb: list) -> None:
    """kb 超上限时就地淘汰:出现次数最少优先,同频更旧(索引小)优先。"""
    while len(kb) > MAX_KB_ENTRIES:
        victim = min(
            range(len(kb)),
            key=lambda i: (int(kb[i].get("occurrences", 1) or 1), i),
        )
        kb.pop(victim)


def remember(
    mem: dict,
    mem_type: str,
    key: str,
    value: Any,
    *,
    confidence: float = 0.8,
    source: str = "extracted",
    workspace_id: str | None = None,
) -> bool:
    """把一条记忆并入 mem（就地修改）。返回是否真的写入/更新了。

    覆盖策略：已存在时，只有新条目 confidence 更高、或同分但来源更可信
    （user_stated > 其它）才覆盖，避免低质抽取覆盖用户明说的事实。
    """
    if mem_type not in _VALID_TYPES or not key:
        return False

    ts = _now_iso()
    entry = {"value": value, "confidence": confidence, "source": source, "timestamp": ts}

    if mem_type == "project_context":
        scopes = _migrate_project_context(mem.get("projectContext", {}))
        mem["projectContext"] = scopes
        scope = _active_project_scope() if workspace_id is None else (workspace_id or "_global")
        bucket = scopes.setdefault(scope, {})
        existing = bucket.get(key)
        if existing and not _should_overwrite(existing, entry):
            return False
        bucket[key] = entry
        return True

    if mem_type in ("user_preference", "life_habit"):
        bucket_name = {
            "user_preference": "userPreferences",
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
        _evict_knowledge(kb)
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
    # A fresh explicit correction replaces an older explicit preference too.
    # Automatic extraction still cannot override a user-confirmed value.
    if incoming.get('source') == 'user_stated':
        return True
    if existing.get('source') == 'user_stated':
        return False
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

def _extraction_system_prompt() -> str:
    allowed = (
        '"user_preference" | "project_context" | "knowledge" | '
        '"life_habit" | "important_date" | "emotion_state"'
    )
    examples = (
        "用户：我主要用 Unity 2022.3 开发\n"
        '→ { "type": "user_preference", "key": "primary_tool", "value": "Unity", "confidence": 0.9 }\n'
        '→ { "type": "project_context", "key": "tool_version", "value": "Unity 2022.3", "confidence": 1.0 }\n\n'
        "用户：我们项目用的是 ECS 架构\n"
        '→ { "type": "project_context", "key": "architecture", "value": "ECS", "confidence": 0.9 }\n\n'
        "用户：我喜欢 async/await 而不是回调\n"
        '→ { "type": "user_preference", "key": "coding_style", "value": "prefer async/await", "confidence": 0.9 }\n\n'
        "用户：查 Qt 文档我一般上 doc.qt.io\n"
        '→ { "type": "knowledge", "key": "常用文档站", "value": { "question": "用户查 Qt 文档常用的网站", "solution": "doc.qt.io" }, "confidence": 0.9 }\n\n'
        "用户：我一般晚上 9 点到凌晨 2 点工作\n"
        '→ { "type": "life_habit", "key": "work_time", "value": "晚上 9 点到凌晨 2 点", "confidence": 0.9 }\n\n'
        "用户：我下周一要交项目\n"
        '→ { "type": "important_date", "key": "project_deadline", "value": { "date": "MM-DD", "note": "项目交付" }, "confidence": 0.9 }\n\n'
        "用户：最近一直很焦虑，压力好大\n"
        '→ { "type": "emotion_state", "key": "recent_stress", "value": "焦虑、压力大", "confidence": 0.8 }'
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
        "抽取规则（核心原则：**宁可漏记，不可错记**——拿不准的一律不要输出）：\n"
        "- 只抽取用户主动陈述的、三个月后仍然成立的事实（\"我喜欢 X\"\"我每天 Y\"\"我下周 Z\"），"
        "不要从助手回复里抽，不要抽临时/情绪化/寒暄内容。\n"
        "- 记「用户是什么样的人」和「用户最近在关注什么主题」，粗颗粒即可；"
        "不要记某个主题下的具体子问题、具体方案、具体改法。\n"
        "- 禁止抽取本轮任务的执行细节：文件名、命令、报错、测试、提交、某次修改的内容。"
        "这些属于当次对话，不是长期记忆。\n"
        "- 禁止把用户对本轮任务的一次性要求（\"这次先别跑测试\"\"这里用中文回复\"）"
        "当成长期偏好；只有用户明确表达了长期倾向才记。\n"
        "- 每条必须原子化：一条只记一件事。"
        "错误：\"用户在做桌宠项目并决定重构语音模块\"（两件事）；"
        "正确：拆成两条，或只保留值得长期记住的那条。\n"
        "- 这是通用助手，不要假设任何特定领域；按用户实际说的领域记。\n"
        "- important_date 的 value 必须是 { date: \"YYYY-MM-DD\" 或 \"MM-DD\", note?: string }。\n"
        f"{knowledge_rule}"
        "- knowledge 只记可复用的通用结论，不记一次性排障过程；"
        "用户提到自己在用/常用的网站、工具、服务值得记。\n"
        "- 用户明确说\"记住这个\"时，才可以突破以上限制照记。\n"
        "- confidence ≥ 0.7 才输出，低于此不要输出。\n"
        f"- 一轮最多 {MAX_EXTRACT_PER_TURN} 条。没有就返回 {{ \"memories\": [] }}。"
        "空数组是常态，不是失败。\n\n"
        "示例：\n" + examples + "\n\n"
        "反例（都不该输出）：\n"
        "用户：帮我把 config.py 第 30 行改成 utf-8 → 执行细节，不记\n"
        "用户：这次回复短一点 → 一次性要求，不记\n"
        "用户：这个 bug 是缓存没失效导致的 → 具体子问题，不记\n"
        "用户：好的，继续 → 寒暄推进，不记"
    )


def _parse_extraction(raw: str) -> list[dict]:
    """解析 LLM 抽取结果。先校验合法条目，再截到 MAX_EXTRACT_PER_TURN。

    无效条目不占名额——避免低质量/坏字段条目把后面的合法记忆挤出窗口。
    """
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
    for m in memories:
        if len(out) >= MAX_EXTRACT_PER_TURN:
            break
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


def extract_from_conversation(
    user_message: str,
    assistant_response: str,
    mode: str = "default",
    *,
    workspace_id: str | None = None,
    should_stop=lambda: False,
) -> int:
    """从一轮对话抽取记忆并持久化。返回写入条数。任何异常都吞掉返回 0。

    设计为在对话完成后的后台线程里调用——不阻塞 UI，失败也不影响对话。
    mode 仅为旧调用兼容保留，不改变抽取范围或模型选择。
    """
    _ = mode
    try:
        if should_stop() or not is_auto_memory_enabled():
            return 0
        if len((user_message or "").strip()) < MIN_EXTRACT_LEN:
            return 0
        system = _extraction_system_prompt()
        user = (
            "用户最新消息：\n" + user_message + "\n\n"
            "助手回复：\n" + (assistant_response or "") + "\n\n"
            "请抽取本轮值得长期记住的事实，按 schema 返回。没有就返回空数组。"
        )
        # 抽取走统一默认解析，避免和对话本身抢同一份温度/模型语义；
        # 实际仍复用同一份 provider 配置。
        from personai.metrics.usage import usage_source

        with usage_source("memory"):
            raw = get_model_service().complete_chat(
                [{"role": "system", "content": system}, {"role": "user", "content": user}],
                timeout=20.0,
            )
    except Exception as e:  # noqa: BLE001
        _log.warning(f"LLM 抽取失败，跳过: {e}")
        return 0

    candidates = _parse_extraction(raw)
    if not candidates:
        return 0

    # Merge after inference under the same lock as explicit corrections.
    with _save_lock:
        if should_stop():
            return 0
        mem = load_memory()
        written = 0
        for c in candidates:
            if remember(
                mem, c["type"], c["key"], c["value"],
                confidence=c["confidence"], source="extracted", workspace_id=workspace_id,
            ):
                written += 1
        if written:
            atomic_write_json(_memory_path(), mem)
    return written


# ---------- 注入 ----------

def _relevance_tokens(text: str) -> set[str]:
    """相关性 token：ASCII 词/数字串 + 中文**二字组**。

    中文按单字切会大量误命中——随便两句话都共用「的/是/我/这」,
    所以这里用二字组。域名与 URL 里的字母数字段落照常按词切,
    但 https/com 这类到处都有的段落要排除,否则任意一条带网址的记忆
    都会被任意一个带网址的问题命中。
    """
    s = str(text or "").lower()
    words = {
        w
        for w in re.findall(r"[a-z0-9]{2,}", s)
        if w not in _RELEVANCE_STOPWORDS
    }
    grams: set[str] = set()
    for run in re.findall(r"[一-龥]+", s):
        if len(run) == 1:
            grams.add(run)
        else:
            grams.update(run[i : i + 2] for i in range(len(run) - 1))
    return words | grams


def _kb_relevant(item: dict, query_tokens: set[str]) -> bool:
    """这条沉淀跟本轮问题有没有关系。"""
    if not query_tokens:
        return False
    text = f"{item.get('question', '')} {item.get('solution', '')}"
    return bool(_relevance_tokens(text) & query_tokens)


def build_memory_section(mode: str = "default", query: str = "") -> str:
    """渲染长期记忆为 system 提示词段。无记忆时返回空串。

    始终包含偏好、当前项目、生活习惯、最近情绪和重要日期——这些是
    「关于用户是谁」,每轮都该在场。

    技术沉淀(knowledgeBase)不同:它是「问到才该想起来」的资料。
    低频条目只在与 query 相关时注入,否则用户随口贴过一次的网址会挂在
    每一轮提示词里,模型看见就会去交代它——问 A 游戏却扯出上次那个数据库。
    高频条目(出现 >= KB_ALWAYS_INJECT_OCCURRENCES 次)视为常用,无条件注入。

    mode 仅为旧调用兼容保留，传入任何值都得到同一套长期关系背景。
    """
    _ = mode
    try:
        mem = load_memory()
    except Exception as e:  # noqa: BLE001
        _log.warning(f"读取失败，跳过注入: {e}")
        return ""

    parts: list[str] = []

    pref_lines = _kv_lines(mem.get("userPreferences", {}))
    if pref_lines:
        parts.append("用户偏好：\n" + "\n".join(pref_lines))

    proj_lines = _kv_lines(_project_facts_for_inject(mem))
    if proj_lines:
        scope = _active_project_scope()
        scope_note = (
            f"（当前项目：{_workspace_label(scope)}）"
            if scope != GLOBAL_PROJECT_SCOPE
            else "（无活跃项目时为全局）"
        )
        parts.append(f"项目上下文{scope_note}：\n" + "\n".join(proj_lines))

    kb = mem.get("knowledgeBase", [])
    # 高频优先、同频新沉淀优先——不能按 append 顺序取前 6 条,
    # 否则条目一多,新记的内容永远排在注入窗口之外
    kb_ranked = [
        item
        for _idx, item in sorted(
            enumerate(kb),
            key=lambda p: (-int(p[1].get("occurrences", 1) or 1), -p[0]),
        )
    ]
    query_tokens = _relevance_tokens(query)
    kb_lines: list[str] = []
    for item in kb_ranked:
        if len(kb_lines) >= MAX_INJECT_PER_BUCKET:
            break
        if not item.get("question"):
            continue
        try:
            occurrences = int(item.get("occurrences", 1) or 1)
        except (TypeError, ValueError):
            occurrences = 1
        # 常用的一直带着;偶发的只在问到时才想起来
        if occurrences < KB_ALWAYS_INJECT_OCCURRENCES and not _kb_relevant(
            item, query_tokens
        ):
            continue
        kb_lines.append(f"- {item.get('question', '')}：{item.get('solution', '')}")
    if kb_lines:
        parts.append("过往技术沉淀：\n" + "\n".join(kb_lines))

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
    # 取最近记录的若干条(dict 插入序,新在后)
    for k, v in list(dates.items())[-MAX_INJECT_PER_BUCKET:]:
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
    """按更新时间取最近若干条渲染。

    不能按插入序取前 6 条:dict 桶只增不删,新记的偏好会永远排在
    注入窗口之外——「记住了却像没记住」。
    """

    def _ts(pair: tuple) -> str:
        v = pair[1]
        return str(v.get("timestamp", "")) if isinstance(v, dict) else ""

    lines = []
    for k, v in sorted(bucket.items(), key=_ts, reverse=True)[
        :MAX_INJECT_PER_BUCKET
    ]:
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
    projectContext 的 key 为 ``{scope}::{fact_key}``，便于按项目删除。
    返回顺序与 _BUCKET_META 一致。
    """
    mem = load_memory()
    out: list[dict] = []
    for bucket, label, kind in _BUCKET_META:
        data = mem.get(bucket)
        if bucket == "projectContext" and isinstance(data, dict):
            scopes = _migrate_project_context(data)
            for scope_id, facts in scopes.items():
                if not isinstance(facts, dict):
                    continue
                scope_label = _workspace_label(scope_id)
                for fact_key, item in facts.items():
                    out.append(
                        {
                            "bucket": bucket,
                            "type_label": label,
                            "kind": "dict",
                            "key": f"{scope_id}{_SCOPE_KEY_SEP}{fact_key}",
                            "index": None,
                            "title": f"[{scope_label}] {fact_key}",
                            "detail": _stringify_value(bucket, item),
                        }
                    )
            continue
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
    """删除一条记忆。dict 桶给 key，list 桶给 index。返回是否删掉。

    projectContext 的 key 为 ``{scope}::{fact_key}``（list_entries 生成的复合句柄）。
    """
    valid_buckets = {b for b, _, _ in _BUCKET_META}
    if bucket not in valid_buckets:
        return False
    mem = load_memory()
    data = mem.get(bucket)
    if bucket == "projectContext" and isinstance(data, dict) and key is not None:
        scopes = _migrate_project_context(data)
        mem["projectContext"] = scopes
        if _SCOPE_KEY_SEP in key:
            scope_id, fact_key = key.split(_SCOPE_KEY_SEP, 1)
        else:
            # 兼容误传扁平 key：在全部 scope 里找
            scope_id, fact_key = "", key
        if scope_id:
            facts = scopes.get(scope_id)
            if isinstance(facts, dict) and fact_key in facts:
                del facts[fact_key]
                if not facts:
                    del scopes[scope_id]
                save_memory(mem)
                return True
            return False
        for sid, facts in list(scopes.items()):
            if isinstance(facts, dict) and fact_key in facts:
                del facts[fact_key]
                if not facts:
                    del scopes[sid]
                save_memory(mem)
                return True
        return False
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
        if bucket == "projectContext" and isinstance(data, dict):
            scopes = _migrate_project_context(data)
            n = sum(
                len(facts)
                for facts in scopes.values()
                if isinstance(facts, dict)
            )
        elif isinstance(data, (dict, list)):
            n = len(data)
        else:
            n = 0
        counts[bucket] = n
        total += n
    counts["total"] = total
    return counts


def clear_all_memories() -> None:
    from personai.memory import store as memory_store
    memory_store.clear()
    save_memory(_empty_memory())


# ---------- 委托协作结论回流 ----------
# 单条结论摘要存进 knowledgeBase 时的长度上限（太长截断，注入时也才不会爆 token）。
MAX_CONCLUSION_LEN = 600


def remember_conclusion(topic: str, conclusion: str, *, source: str = "discussion") -> bool:
    """把一场多帮手委托协作的结论沉进长期记忆（knowledgeBase 桶）。

    topic 当 question、conclusion 当 solution，复用 remember() 的去重逻辑：
    同主题再次协作会累加 occurrences 而非重复存。这是**用户显式动作**触发
    （委托结果区的「存入记忆」按钮），不受自动记忆开关影响。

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
        data = read_json(_app_config_path())
        if isinstance(data, dict) and "autoMemoryEnabled" in data:
            return bool(data["autoMemoryEnabled"])
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return True


@serialized_app_config
def set_auto_memory_enabled(enabled: bool) -> None:
    """开/关自动记忆，merge 写回 app-config.json（不动其它配置）。"""
    path = _app_config_path()
    with _save_lock:
        try:
            data = read_json(path)
            if not isinstance(data, dict):
                data = {}
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            data = {}
        data["autoMemoryEnabled"] = bool(enabled)
        atomic_write_json(path, data)
