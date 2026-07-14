"""能力帮手存储（领域无关）。

每个「帮手」代表主桌宠可调用的一种能力/处理视角：有名字、一段 persona
（兼容旧数据，用户侧理解为「擅长什么」），并可挂一个**已配置的模型**
（providerId，空=用默认模型）。帮手与角色卡（roles/）解耦——角色卡是主桌宠
平时的人设，帮手只负责处理委托时的能力分工。

存储：`.personai/discussion-members.json`
  {"members": [{"id", "name", "persona", "providerId", "createdAt"}]}

底座对所有帮手一视同仁，这里不出现任何具体领域名词。
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .config import atomic_write_json, get_personai_dir

_save_lock = threading.Lock()

# 帮手形象类型。底座不带任何角色素材，形象 100% 由用户在 UI 里配置；
# 没配图时回退到 placeholder（染色占位头像），保证永远有个像样的形象。
AVATAR_KINDS = ("placeholder", "image", "gif", "spritesheet")

# 给默认帮手循环分配的主题色（与协作气泡配色呼应）。
_DEFAULT_TINTS = ["#8cb4ff", "#d29bff", "#7fe0a8", "#ffcf8c", "#ff9bb0", "#7fe0e0"]


def _default_avatar() -> dict:
    return {"kind": "placeholder", "path": ""}


def _normalize_avatar(raw: Any) -> dict:
    """把任意读到的 avatar 补全成合法结构。"""
    if not isinstance(raw, dict):
        return _default_avatar()
    kind = raw.get("kind")
    if kind not in AVATAR_KINDS:
        kind = "placeholder"
    path = raw.get("path")
    path = path if isinstance(path, str) else ""
    avatar = {"kind": kind, "path": path}
    # spritesheet 可带可选的网格信息（行列），保留下来给渲染层用。
    if kind == "spritesheet" and isinstance(raw.get("grid"), dict):
        avatar["grid"] = raw["grid"]
    return avatar

# 首次使用时播下的中性默认帮手——不绑定任何领域，只描述处理能力。
_DEFAULT_MEMBERS = [
    {
        "name": "通用帮手",
        "persona": "处理没有明确专业归属的委托，按目标、上下文和约束给出可用结果。",
    },
    {
        "name": "资料帮手",
        "persona": "负责查找、整理和对比资料，优先说明来源、限制和可验证信息。",
    },
    {
        "name": "执行帮手",
        "persona": "负责把明确的委托推进成具体产出，必要时拆小步骤并反馈验证结果。",
    },
]

_LEGACY_DEFAULT_RENAMES = {
    "提案者": _DEFAULT_MEMBERS[0],
    "方案帮手": _DEFAULT_MEMBERS[0],
    "质疑者": _DEFAULT_MEMBERS[1],
    "检查帮手": _DEFAULT_MEMBERS[1],
    "权衡者": _DEFAULT_MEMBERS[2],
    "整理帮手": _DEFAULT_MEMBERS[2],
}


def _store_path() -> Path:
    return get_personai_dir() / "discussion-members.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _empty_store() -> dict:
    return {"members": []}


def _load() -> dict:
    try:
        data = json.loads(_store_path().read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return _empty_store()
    if not isinstance(data, dict):
        return _empty_store()
    members = data.get("members")
    if not isinstance(members, list):
        members = []
    clean = []
    for i, m in enumerate(members):
        if not (isinstance(m, dict) and m.get("id") and m.get("name")):
            continue
        # 补全形象字段，老记录无 avatar/tint 时给默认，保证向后兼容。
        m["avatar"] = _normalize_avatar(m.get("avatar"))
        tint = m.get("tint")
        if not (isinstance(tint, str) and tint.strip()):
            m["tint"] = _DEFAULT_TINTS[i % len(_DEFAULT_TINTS)]
        clean.append(m)
    return {"members": clean}


def _save(store: dict) -> None:
    atomic_write_json(_store_path(), store)


def _slug(name: str) -> str:
    s = re.sub(r"[^\w\-]+", "-", name.strip().lower()).strip("-")
    return s or "member"


def _unique_id(base: str, existing: set[str]) -> str:
    wid = base
    i = 2
    while wid in existing:
        wid = f"{base}-{i}"
        i += 1
    return wid


def list_members() -> list[dict]:
    """返回帮手列表（id/name/persona/providerId/createdAt）。

    若从未配置过任何帮手，自动播下一组中性默认帮手并落盘，保证委托开箱即用。
    """
    store = _load()
    if not store["members"]:
        seed_default_members()
        store = _load()
    if _migrate_legacy_defaults(store):
        _save(store)
    return list(store["members"])


def _migrate_legacy_defaults(store: dict) -> bool:
    changed = False
    for member in store.get("members", []):
        name = member.get("name")
        spec = _LEGACY_DEFAULT_RENAMES.get(name)
        if spec is None:
            continue
        member["name"] = spec["name"]
        member["persona"] = spec["persona"]
        changed = True
    return changed


def get_member(member_id: str) -> Optional[dict]:
    for m in _load()["members"]:
        if m["id"] == member_id:
            return m
    return None


def seed_default_members() -> None:
    """仅在当前没有任何帮手时，写入默认帮手。已有帮手则什么都不做。"""
    with _save_lock:
        store = _load()
        if store["members"]:
            return
        existing: set[str] = set()
        seeded = []
        for i, spec in enumerate(_DEFAULT_MEMBERS):
            wid = _unique_id(_slug(spec["name"]), existing)
            existing.add(wid)
            seeded.append(
                {
                    "id": wid,
                    "name": spec["name"],
                    "persona": spec["persona"],
                    "providerId": "",
                    "tint": _DEFAULT_TINTS[i % len(_DEFAULT_TINTS)],
                    "avatar": _default_avatar(),
                    "createdAt": _now_iso(),
                }
            )
        store["members"] = seeded
        _save(store)


def add_member(
    name: str,
    persona: str,
    provider_id: str = "",
    *,
    tint: str = "",
    avatar: Optional[dict] = None,
) -> dict:
    """新增一个能力帮手。name 为空则抛 ValueError。"""
    display = (name or "").strip()
    if not display:
        raise ValueError("帮手名字不能为空。")
    with _save_lock:
        store = _load()
        existing = {m["id"] for m in store["members"]}
        wid = _unique_id(_slug(display), existing)
        idx = len(store["members"])
        entry = {
            "id": wid,
            "name": display,
            "persona": (persona or "").strip(),
            "providerId": (provider_id or "").strip(),
            "tint": tint.strip() if tint and tint.strip() else _DEFAULT_TINTS[idx % len(_DEFAULT_TINTS)],
            "avatar": _normalize_avatar(avatar) if avatar is not None else _default_avatar(),
            "createdAt": _now_iso(),
        }
        store["members"].append(entry)
        _save(store)
        return entry


def update_member(
    member_id: str,
    *,
    name: Optional[str] = None,
    persona: Optional[str] = None,
    provider_id: Optional[str] = None,
    tint: Optional[str] = None,
    avatar: Optional[dict] = None,
) -> bool:
    """更新帮手字段（仅更新非 None 的项）。id 不存在返回 False。"""
    with _save_lock:
        store = _load()
        for m in store["members"]:
            if m["id"] == member_id:
                if name is not None:
                    new_name = name.strip()
                    if not new_name:
                        raise ValueError("帮手名字不能为空。")
                    m["name"] = new_name
                if persona is not None:
                    m["persona"] = persona.strip()
                if provider_id is not None:
                    m["providerId"] = provider_id.strip()
                if tint is not None:
                    m["tint"] = tint.strip()
                if avatar is not None:
                    m["avatar"] = _normalize_avatar(avatar)
                _save(store)
                return True
    return False


def remove_member(member_id: str) -> None:
    """删除一个帮手。"""
    with _save_lock:
        store = _load()
        store["members"] = [m for m in store["members"] if m["id"] != member_id]
        _save(store)
