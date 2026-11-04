"""角色卡与分层提示词加载。

角色卡 `roles/<id>.json` 定义助手的人设（领域无关）；提示词按层拆开维护：

    roles/<id>/system.md
    roles/<id>/identity.md
    roles/<id>/soul.md
    roles/<id>/style.md

四层至少要有一层非空，否则视为角色损坏。旧的单文件 `roles/<id>.prompt.md`
与 `styles/` 多风格目录已于 2026-09-22 移除，不再回退读取。
默认角色 personal-work-partner 本身就是中性、pack 感知的——领域能力来自
启用并匹配到的 pack，而不是写死在角色里。

移植自 Electron 原型的 lib/role-loader.ts。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from personai.config import get_app_root

DEFAULT_ROLE = "personal-work-partner"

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
class RolePromptLayers:
    system: str = ""
    identity: str = ""
    soul: str = ""
    style: str = ""

    def has_content(self) -> bool:
        return bool(self.system or self.identity or self.soul or self.style)


@dataclass
class LoadedRole:
    card: RoleCard
    layers: RolePromptLayers = field(default_factory=RolePromptLayers)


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


def _read_optional_text(path: Path) -> str:
    try:
        return path.read_text("utf-8").strip()
    except (FileNotFoundError, OSError, UnicodeError):
        return ""


def _load_prompt_layers(roles_dir: Path, role_id: str) -> RolePromptLayers:
    layer_dir = roles_dir / role_id
    return RolePromptLayers(
        system=_read_optional_text(layer_dir / "system.md"),
        identity=_read_optional_text(layer_dir / "identity.md"),
        soul=_read_optional_text(layer_dir / "soul.md"),
        style=_read_optional_text(layer_dir / "style.md"),
    )


def load_role(role_id: str) -> LoadedRole:
    roles_dir = _roles_dir()
    role_path = roles_dir / f"{role_id}.json"

    raw = json.loads(role_path.read_text("utf-8"))
    _assert_valid(raw, role_id)
    layers = _load_prompt_layers(roles_dir, role_id)
    if not layers.has_content():
        raise FileNotFoundError(
            f'Role "{role_id}" has no layered prompts under roles/{role_id}/.'
        )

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
    return LoadedRole(card=card, layers=layers)


def load_default_role() -> LoadedRole:
    return load_role(DEFAULT_ROLE)
