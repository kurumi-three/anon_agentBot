"""角色卡加载。

角色卡定义助手的人设（领域无关）：`roles/<id>.json` + `roles/<id>.prompt.md`。
默认角色 personal-work-partner 本身就是中性、pack 感知的——领域能力来自
启用并匹配到的 pack，而不是写死在角色里。

移植自 Electron 原型的 lib/role-loader.ts。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .config import get_app_root

DEFAULT_WORK_ROLE = "personal-work-partner"
DEFAULT_COMPANION_ROLE = "companion"

_REQUIRED_STR = ("id", "name", "archetype", "positioning", "tone")
_REQUIRED_LIST = ("personality", "abilities", "rules")


@dataclass
class RoleCard:
    id: str
    name: str
    archetype: str
    positioning: str
    tone: str
    personality: list[str]
    abilities: list[str]
    rules: list[str]
    avatar_signals: dict


@dataclass
class LoadedRole:
    card: RoleCard
    prompt: str


def _roles_dir() -> Path:
    return get_app_root() / "roles"


def _assert_valid(raw: dict, role_id: str) -> None:
    missing: list[str] = []
    for key in _REQUIRED_STR:
        if not raw.get(key):
            missing.append(key)
    for key in _REQUIRED_LIST:
        if not isinstance(raw.get(key), list):
            missing.append(f"{key} (must be array)")
    if missing:
        raise ValueError(
            f'Role card "{role_id}" is missing or malformed required fields: '
            + ", ".join(missing)
        )


def load_role(role_id: str) -> LoadedRole:
    roles_dir = _roles_dir()
    role_path = roles_dir / f"{role_id}.json"
    prompt_path = roles_dir / f"{role_id}.prompt.md"

    raw = json.loads(role_path.read_text("utf-8"))
    _assert_valid(raw, role_id)
    prompt = prompt_path.read_text("utf-8")

    card = RoleCard(
        id=raw["id"],
        name=raw["name"],
        archetype=raw["archetype"],
        positioning=raw["positioning"],
        tone=raw["tone"],
        personality=raw["personality"],
        abilities=raw["abilities"],
        rules=raw["rules"],
        avatar_signals=raw.get("avatarSignals", {}),
    )
    return LoadedRole(card=card, prompt=prompt)


def load_role_by_mode(mode: str) -> LoadedRole:
    """work → 工作搭档；其它（companion/default）→ 陪伴角色。"""
    role_id = DEFAULT_WORK_ROLE if mode == "work" else DEFAULT_COMPANION_ROLE
    return load_role(role_id)


def load_default_role() -> LoadedRole:
    return load_role(DEFAULT_WORK_ROLE)
