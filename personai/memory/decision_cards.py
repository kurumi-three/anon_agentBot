"""决策卡:多帮手讨论/委派收敛后的结构化沉淀,供后续委托检索注入。

思路借自 Assay(sources → analysis → decision → knowledge):每场讨论的
summary 不再只躺在会话归档里,而是切成「结论/关键依据/风险取舍/下一步」
四段落成一张卡;新委托开始时按主题相关性捞卡注入协调器与帮手的 prompt,
避免同类问题从零重吵。

存储与工程约定全部沿用项目既有范式:
- JSON 文件 + config.atomic_write_json 原子写 + 模块级锁(仿 members.py);
- 数据在 get_personai_dir()/knowledge/decision-cards.json;
- 写盘后 event_bus.publish("knowledge.updated"),UI 走快照通道刷新;
- 四段切分与前端 App.tsx parseSummary 同一套行首关键词约定,互相容错。
"""
from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from personai.config import atomic_write_json, get_personai_dir
from personai.common.event_bus import publish
from personai.common.log import get_logger

_log = get_logger("decision_cards")

_save_lock = threading.Lock()

# 存量上限:超过后丢最旧的卡,防止无限膨胀拖慢检索与快照。
_MAX_CARDS = 200
# 注入预算:全部卡片格式化后的总字符数(prompt 里还有轮次记录等,不能喧宾夺主)。
_BLOCK_BUDGET = 600

# 四段行首关键词(与 ui/src/App.tsx SUMMARY_KEYS 同约定,双方柔性解析)。
_SECTION_ALIASES: list[tuple[str, tuple[str, ...]]] = [
    ("conclusion", ("结论",)),
    ("evidence", ("关键依据", "依据")),
    ("risks", ("风险/取舍", "风险取舍", "风险", "取舍")),
    ("next", ("下一步", "后续", "行动")),
]

_LEAD_STRIP_RE = re.compile(r"^[\s#*\-—•【\[\d.、)()]+")
_SEP_STRIP_RE = re.compile(r"^[:：\-—\s]+")
_TOKEN_SPLIT_RE = re.compile(r"[^0-9a-zA-Z]+")


def _store_path() -> Path:
    return get_personai_dir() / "knowledge" / "decision-cards.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _empty_store() -> dict:
    return {"cards": []}


def _load() -> dict:
    try:
        data = json.loads(_store_path().read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return _empty_store()
    if not isinstance(data, dict):
        return _empty_store()
    cards = data.get("cards")
    if not isinstance(cards, list):
        return _empty_store()
    clean = []
    for c in cards:
        if not (isinstance(c, dict) and c.get("id") and isinstance(c.get("raw"), str)):
            continue
        c.setdefault("title", "未命名委托")
        c.setdefault("topic", "")
        c.setdefault("conclusion", "")
        c.setdefault("evidence", "")
        c.setdefault("risks", "")
        c.setdefault("next", "")
        c.setdefault("sessionId", "")
        c.setdefault("participants", [])
        c.setdefault("status", "adopted")
        c.setdefault("createdAt", _now_iso())
        c.setdefault("usedCount", 0)
        c.setdefault("lastUsedAt", None)
        clean.append(c)
    return {"cards": clean}


def _save(store: dict) -> None:
    atomic_write_json(_store_path(), store)


def _publish_updated(store: dict, **extra: object) -> None:
    try:
        publish("knowledge.updated", {"count": len(store["cards"]), **extra})
    except Exception as exc:  # noqa: BLE001
        _log.warning(f"发布 knowledge.updated 失败: {exc}")


def _match_section(line: str) -> Optional[str]:
    """行首命中四段关键词则返回段名,否则 None。"""
    head = _LEAD_STRIP_RE.sub("", line).strip()
    if not head:
        return None
    for field_name, aliases in _SECTION_ALIASES:
        for alias in aliases:
            if head.startswith(alias):
                rest = head[len(alias):]
                # 关键词后必须紧跟分隔符/结尾,避免「结论性发言」这类误命中
                if not rest or _SEP_STRIP_RE.match(rest) or rest[0] in "]】":
                    return field_name
    return None


def _section_body_start(line: str, field_name: str) -> str:
    """去掉行首关键词与分隔符,留下同行正文。"""
    head = _LEAD_STRIP_RE.sub("", line).strip()
    for f, aliases in _SECTION_ALIASES:
        if f != field_name:
            continue
        for alias in sorted(aliases, key=len, reverse=True):
            if head.startswith(alias):
                rest = head[len(alias):]
                rest = rest.lstrip("]】")
                return _SEP_STRIP_RE.sub("", rest).strip()
    return head


def split_summary(text: str) -> dict[str, str]:
    """把收敛文本切成四段;一个关键词都没命中时全文归入 conclusion。"""
    sections: dict[str, list[str]] = {"conclusion": [], "evidence": [], "risks": [], "next": []}
    current: Optional[str] = None
    matched_any = False
    for raw_line in (text or "").splitlines():
        line = raw_line.rstrip()
        if not line.strip():
            continue
        field_name = _match_section(line)
        if field_name:
            matched_any = True
            current = field_name
            first = _section_body_start(line, field_name)
            if first:
                sections[field_name].append(first)
            continue
        if current:
            sections[current].append(line.strip())
    if not matched_any:
        body = (text or "").strip()
        return {"conclusion": body, "evidence": "", "risks": "", "next": ""}
    return {k: "\n".join(v).strip() for k, v in sections.items()}


def add_card_from_summary(
    session_id: str,
    topic: str,
    summary_text: str,
    participants: Optional[list[str]] = None,
) -> Optional[dict]:
    """收敛文本落成一张决策卡;空摘要不落。同 session 重复收敛时覆盖旧卡。"""
    body = (summary_text or "").strip()
    if not body:
        return None
    topic_clean = (topic or "").strip()
    title = topic_clean.splitlines()[0].strip()[:40] if topic_clean else ""
    parts = split_summary(body)
    card = {
        "id": f"dec-{uuid.uuid4().hex[:12]}",
        "title": title or "未命名委托",
        "topic": topic_clean,
        "conclusion": parts["conclusion"],
        "evidence": parts["evidence"],
        "risks": parts["risks"],
        "next": parts["next"],
        "raw": body,
        "sessionId": str(session_id or ""),
        "participants": [str(p) for p in (participants or []) if str(p).strip()],
        "status": "adopted",
        "createdAt": _now_iso(),
        "usedCount": 0,
        "lastUsedAt": None,
    }
    with _save_lock:
        store = _load()
        if card["sessionId"]:
            store["cards"] = [c for c in store["cards"] if c.get("sessionId") != card["sessionId"]]
        store["cards"].insert(0, card)
        store["cards"] = store["cards"][:_MAX_CARDS]
        _save(store)
        _publish_updated(store, added=card["id"])
    return card


def list_cards(limit: int = 50) -> list[dict]:
    cards = _load()["cards"]
    return list(cards[: max(0, int(limit))])


def remove_card(card_id: str) -> bool:
    with _save_lock:
        store = _load()
        before = len(store["cards"])
        store["cards"] = [c for c in store["cards"] if c.get("id") != card_id]
        if len(store["cards"]) == before:
            return False
        _save(store)
        _publish_updated(store, removed=card_id)
    return True


def mark_used(card_ids: list[str]) -> None:
    wanted = {str(i) for i in card_ids if str(i).strip()}
    if not wanted:
        return
    with _save_lock:
        store = _load()
        now = _now_iso()
        changed = False
        for c in store["cards"]:
            if c.get("id") in wanted:
                c["usedCount"] = int(c.get("usedCount") or 0) + 1
                c["lastUsedAt"] = now
                changed = True
        if changed:
            _save(store)
            _publish_updated(store)


def _score_card(card: dict, query: str) -> int:
    """主题相关性打分(简化自 knowledge_loader._score_doc:标题重、正文轻)。"""
    q = (query or "").lower().strip()
    if not q:
        return 0
    score = 0
    title = str(card.get("title") or "").lower()
    heavy = f"{title} {str(card.get('topic') or '').lower()}"
    body = f"{str(card.get('conclusion') or '')} {str(card.get('next') or '')}".lower()
    # 英文/数字 token
    for part in _TOKEN_SPLIT_RE.split(q):
        if len(part) < 2:
            continue
        if part in heavy:
            score += 3
        elif part in body:
            score += 1
    # 中文:连续 CJK 块整块命中,长块再 2 字滑窗
    for block in re.findall(r"[一-龥]{2,}", q):
        if block in heavy:
            score += 4
        elif block in body:
            score += 2
        elif len(block) >= 4:
            for i in range(0, len(block) - 1, 2):
                bi = block[i : i + 2]
                if bi in heavy:
                    score += 2
                elif bi in body:
                    score += 1
    return score


def find_relevant(topic: str, limit: int = 3, *, exclude_session_id: str = "") -> list[dict]:
    """按主题检索最相关的决策卡(0 分不入选),同分新卡优先。"""
    cards = _load()["cards"]
    if exclude_session_id:
        cards = [c for c in cards if c.get("sessionId") != exclude_session_id]
    scored = [(c, _score_card(c, topic)) for c in cards]
    scored = [p for p in scored if p[1] > 0]
    # 两段稳定排序:先按创建时间降序,再按分数降序 → 同分时新卡在前。
    scored.sort(key=lambda p: str(p[0].get("createdAt") or ""), reverse=True)
    scored.sort(key=lambda p: p[1], reverse=True)
    return [c for c, _ in scored[: max(0, int(limit))]]


def _clip(text: str, limit: int) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= limit else t[: limit - 1].rstrip() + "…"


def format_cards_block(cards: list[dict], budget: int = _BLOCK_BUDGET) -> str:
    """把决策卡渲染成注入 prompt 的紧凑文本;空列表返回空串。"""
    if not cards:
        return ""
    lines = ["[过往相关决策](此前讨论已收敛;如无新证据不要重开,可在其上推进)"]
    used = len(lines[0])
    for i, c in enumerate(cards, 1):
        piece = (
            f"{i}.《{_clip(str(c.get('title') or ''), 30)}》"
            f"结论: {_clip(str(c.get('conclusion') or c.get('raw') or ''), 130)}"
        )
        nxt = _clip(str(c.get("next") or ""), 60)
        if nxt:
            piece += f" 下一步: {nxt}"
        if used + len(piece) + 1 > budget:
            break
        lines.append(piece)
        used += len(piece) + 1
    return "\n".join(lines) if len(lines) > 1 else ""


def build_prior_knowledge(topic: str, *, exclude_session_id: str = "", limit: int = 3) -> str:
    """检索 → 计使用 → 渲染,一步到位;无命中返回空串。绝不抛异常。"""
    try:
        cards = find_relevant(topic, limit=limit, exclude_session_id=exclude_session_id)
        if not cards:
            return ""
        block = format_cards_block(cards)
        if block:
            mark_used([str(c.get("id") or "") for c in cards])
        return block
    except Exception as exc:  # noqa: BLE001
        _log.warning(f"检索历史决策失败(忽略,不影响本场讨论): {exc}")
        return ""
