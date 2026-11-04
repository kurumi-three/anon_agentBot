"""能力帮手存储（领域无关）。

每个「帮手」代表主桌宠可调用的一种工作配置：有名字、职责说明、工作方式、
介入条件，并可挂一个**已配置的模型**（providerId，空=用默认模型）。
帮手与角色卡（roles/）解耦——角色卡是主桌宠的人设，帮手只负责工作分工。

存储：`.personai/discussion-members.json`
旧字段 persona 保留为 description 的兼容投影，不能再作为权威人设字段。

底座对所有帮手一视同仁，这里不出现任何具体领域名词。
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from personai.workspace import member_profiles
from personai.config import atomic_write_json, get_personai_dir

_save_lock = threading.RLock()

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

# 首次使用时播下的中性默认帮手——不绑定领域，只定义工作职责。
_DEFAULT_MEMBERS = [
    preset
    for preset_id in ("general", "research", "execution")
    if (preset := member_profiles.get_profile_preset(preset_id)) is not None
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


def list_members(*, seed_defaults: bool = True) -> list[dict]:
    """返回帮手列表，并把旧 persona 记录迁移为结构化工作配置。

    若从未配置过任何帮手，自动播下一组中性默认帮手并落盘，保证委托开箱即用。
    """
    with _save_lock:
        store = _load()
        if not store["members"] and seed_defaults:
            seed_default_members()
            store = _load()
        changed = _migrate_legacy_defaults(store)
        changed = _migrate_profiles(store) or changed
        if changed:
            _save(store)
        return list(store["members"])


def _migrate_legacy_defaults(store: dict) -> bool:
    changed = False
    for member in store.get("members", []):
        name = member.get("name")
        spec = _LEGACY_DEFAULT_RENAMES.get(name)
        if spec is None:
            continue
        if member.get("name") != spec["name"]:
            member["name"] = spec["name"]
            changed = True
        # Keep this compatibility rewrite idempotent. In particular, opening
        # the configuration dialog repeatedly should not rewrite the store.
        if member.get("persona") != spec["description"]:
            member["persona"] = spec["description"]
            changed = True
    return changed


def _migrate_profiles(store: dict) -> bool:
    changed = False
    for member in store.get("members", []):
        has_structured_profile = any(
            key in member
            for key in (
                "description",
                "instructions",
                "callConditions",
                "profilePresetId",
            )
        )
        profile = member_profiles.normalized_member_profile(member)
        if not has_structured_profile:
            preset = member_profiles.get_profile_preset(
                member_profiles.infer_profile_preset(member)
            )
            if preset is not None and preset["id"] != member_profiles.CUSTOM_PRESET_ID:
                profile = {
                    "description": preset["description"],
                    "instructions": preset["instructions"],
                    "callConditions": list(preset["callConditions"]),
                    "profilePresetId": preset["id"],
                    "profileRevision": 1,
                }
        updated_at = str(
            member.get("profileUpdatedAt")
            or member.get("updatedAt")
            or member.get("createdAt")
            or _now_iso()
        )
        normalized_fields = {
            **profile,
            "persona": profile["description"],
            "profileSchemaVersion": member_profiles.PROFILE_SCHEMA_VERSION,
            "profileUpdatedAt": updated_at,
        }
        for key, value in normalized_fields.items():
            if member.get(key) != value:
                member[key] = value
                changed = True
    return changed


def get_member(member_id: str) -> Optional[dict]:
    with _save_lock:
        store = _load()
        changed = _migrate_legacy_defaults(store)
        changed = _migrate_profiles(store) or changed
        if changed:
            _save(store)
        for m in store["members"]:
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
            now = _now_iso()
            seeded.append(
                {
                    "id": wid,
                    "name": spec["name"],
                    "description": spec["description"],
                    "instructions": spec["instructions"],
                    "callConditions": list(spec["callConditions"]),
                    "profilePresetId": spec["id"],
                    "profileRevision": 1,
                    "profileSchemaVersion": member_profiles.PROFILE_SCHEMA_VERSION,
                    "profileUpdatedAt": now,
                    "persona": spec["description"],
                    "providerId": "",
                    "tint": _DEFAULT_TINTS[i % len(_DEFAULT_TINTS)],
                    "avatar": _default_avatar(),
                    "createdAt": now,
                    "updatedAt": now,
                }
            )
        store["members"] = seeded
        _save(store)


def add_member(
    name: str,
    persona: str = "",
    provider_id: str = "",
    *,
    description: Optional[str] = None,
    instructions: Optional[str] = None,
    call_conditions: Any = None,
    profile_preset_id: str = "",
    tint: str = "",
    avatar: Optional[dict] = None,
) -> dict:
    """新增一个能力帮手。name 为空则抛 ValueError。"""
    display = (name or "").strip()
    if not display:
        raise ValueError("帮手名字不能为空。")
    preset = member_profiles.get_profile_preset(profile_preset_id)
    description_text = (
        str(description).strip()
        if description is not None
        else str(persona or "").strip()
    )
    instructions_text = str(instructions or "").strip()
    conditions = member_profiles.normalize_call_conditions(call_conditions)
    if preset is not None and preset["id"] != member_profiles.CUSTOM_PRESET_ID:
        if not description_text:
            description_text = str(preset["description"])
        if instructions is None:
            instructions_text = str(preset["instructions"])
        if call_conditions is None:
            conditions = list(preset["callConditions"])
    preset_id = (
        str(preset["id"])
        if preset is not None
        else member_profiles.CUSTOM_PRESET_ID
    )
    with _save_lock:
        store = _load()
        existing = {m["id"] for m in store["members"]}
        wid = _unique_id(_slug(display), existing)
        idx = len(store["members"])
        now = _now_iso()
        entry = {
            "id": wid,
            "name": display,
            "description": description_text,
            "instructions": instructions_text,
            "callConditions": conditions,
            "profilePresetId": preset_id,
            "profileRevision": 1,
            "profileSchemaVersion": member_profiles.PROFILE_SCHEMA_VERSION,
            "profileUpdatedAt": now,
            "persona": description_text,
            "providerId": (provider_id or "").strip(),
            "tint": tint.strip() if tint and tint.strip() else _DEFAULT_TINTS[idx % len(_DEFAULT_TINTS)],
            "avatar": _normalize_avatar(avatar) if avatar is not None else _default_avatar(),
            "createdAt": now,
            "updatedAt": now,
        }
        store["members"].append(entry)
        _save(store)
        return entry


def update_member(
    member_id: str,
    *,
    name: Optional[str] = None,
    persona: Optional[str] = None,
    description: Optional[str] = None,
    instructions: Optional[str] = None,
    call_conditions: Any = None,
    profile_preset_id: Optional[str] = None,
    provider_id: Optional[str] = None,
    tint: Optional[str] = None,
    avatar: Optional[dict] = None,
) -> bool:
    """更新帮手字段（仅更新非 None 的项）。id 不存在返回 False。"""
    with _save_lock:
        store = _load()
        migration_changed = _migrate_legacy_defaults(store)
        migration_changed = _migrate_profiles(store) or migration_changed
        for m in store["members"]:
            if m["id"] == member_id:
                changed = False
                profile_text_changed = False
                selected_preset = None
                if profile_preset_id is not None:
                    selected_preset = member_profiles.get_profile_preset(profile_preset_id)
                    if (
                        selected_preset is not None
                        and selected_preset["id"] != member_profiles.CUSTOM_PRESET_ID
                    ):
                        # Selecting a built-in preset applies its complete work
                        # profile. Explicit field values still win, which keeps
                        # the API useful for advanced/custom editors.
                        if description is None:
                            description = selected_preset["description"]
                        if instructions is None:
                            instructions = selected_preset["instructions"]
                        if call_conditions is None:
                            call_conditions = selected_preset["callConditions"]
                if name is not None:
                    new_name = name.strip()
                    if not new_name:
                        raise ValueError("帮手名字不能为空。")
                    if m.get("name") != new_name:
                        m["name"] = new_name
                        changed = True
                new_description = description
                if new_description is None and persona is not None:
                    new_description = persona
                if new_description is not None:
                    normalized_description = new_description.strip()
                    if (
                        m.get("description") != normalized_description
                        or m.get("persona") != normalized_description
                    ):
                        m["description"] = normalized_description
                        m["persona"] = normalized_description
                        changed = True
                        profile_text_changed = True
                if instructions is not None:
                    normalized_instructions = instructions.strip()
                    if m.get("instructions") != normalized_instructions:
                        m["instructions"] = normalized_instructions
                        changed = True
                        profile_text_changed = True
                if call_conditions is not None:
                    normalized_conditions = member_profiles.normalize_call_conditions(
                        call_conditions
                    )
                    if m.get("callConditions") != normalized_conditions:
                        m["callConditions"] = normalized_conditions
                        changed = True
                        profile_text_changed = True
                if profile_preset_id is not None:
                    preset = selected_preset
                    normalized_preset_id = (
                        str(preset["id"])
                        if preset is not None
                        else member_profiles.CUSTOM_PRESET_ID
                    )
                    if m.get("profilePresetId") != normalized_preset_id:
                        m["profilePresetId"] = normalized_preset_id
                        changed = True
                elif profile_text_changed:
                    # Edited profile text is no longer an untouched built-in
                    # preset, even if that was its original source.
                    if m.get("profilePresetId") != member_profiles.CUSTOM_PRESET_ID:
                        m["profilePresetId"] = member_profiles.CUSTOM_PRESET_ID
                        changed = True
                if provider_id is not None:
                    normalized_provider = provider_id.strip()
                    if m.get("providerId") != normalized_provider:
                        m["providerId"] = normalized_provider
                        changed = True
                if tint is not None:
                    normalized_tint = tint.strip()
                    if m.get("tint") != normalized_tint:
                        m["tint"] = normalized_tint
                        changed = True
                if avatar is not None:
                    normalized_avatar = _normalize_avatar(avatar)
                    if m.get("avatar") != normalized_avatar:
                        m["avatar"] = normalized_avatar
                        changed = True
                if changed:
                    try:
                        revision = max(1, int(m.get("profileRevision") or 1))
                    except (TypeError, ValueError):
                        revision = 1
                    now = _now_iso()
                    m["profileRevision"] = revision + 1
                    m["profileSchemaVersion"] = member_profiles.PROFILE_SCHEMA_VERSION
                    m["profileUpdatedAt"] = now
                    m["updatedAt"] = now
                    _save(store)
                elif migration_changed:
                    _save(store)
                return True
        if migration_changed:
            _save(store)
    return False


def remove_member(member_id: str) -> None:
    """删除一个帮手。"""
    with _save_lock:
        store = _load()
        store["members"] = [m for m in store["members"] if m["id"] != member_id]
        _save(store)
