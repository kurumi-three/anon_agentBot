"""角色卡与分层提示词加载。

角色卡定义助手的人设（领域无关）。旧格式继续支持：
`roles/<id>.json` + `roles/<id>.prompt.md`。

新格式把长期角色拆成可独立维护的层：

    roles/<id>/system.md
    roles/<id>/identity.md
    roles/<id>/soul.md
    roles/<id>/style.md

存在任意分层文件时，prompt_builder 优先使用新格式；旧 prompt.md 仅作兼容回退。
迁移期间仍会只读兼容旧的 styles/*.md，但它们不再表示可切换模式。
默认角色 personal-work-partner 本身就是中性、pack 感知的——领域能力来自
启用并匹配到的 pack，而不是写死在角色里。

移植自 Electron 原型的 lib/role-loader.ts。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .config import get_app_root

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
    prompt: str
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


def _load_style(layer_dir: Path) -> str:
    """读取唯一 style；旧 styles 目录仅作确定性迁移回退。"""
    style = _read_optional_text(layer_dir / "style.md")
    if style:
        return style

    styles_dir = layer_dir / "styles"
    candidates = [
        styles_dir / "default.md",
        styles_dir / "focused.md",
    ]
    try:
        candidates.extend(sorted(styles_dir.glob("*.md")))
    except OSError:
        pass

    seen: set[Path] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        content = _read_optional_text(candidate)
        if content:
            return content
    return ""


def _load_prompt_layers(roles_dir: Path, role_id: str) -> RolePromptLayers:
    layer_dir = roles_dir / role_id
    return RolePromptLayers(
        system=_read_optional_text(layer_dir / "system.md"),
        identity=_read_optional_text(layer_dir / "identity.md"),
        soul=_read_optional_text(layer_dir / "soul.md"),
        style=_load_style(layer_dir),
    )


def load_role(role_id: str) -> LoadedRole:
    roles_dir = _roles_dir()
    role_path = roles_dir / f"{role_id}.json"
    prompt_path = roles_dir / f"{role_id}.prompt.md"

    raw = json.loads(role_path.read_text("utf-8"))
    _assert_valid(raw, role_id)
    prompt = _read_optional_text(prompt_path)
    layers = _load_prompt_layers(roles_dir, role_id)
    if not prompt and not layers.has_content():
        raise FileNotFoundError(
            f'Role "{role_id}" has neither a legacy prompt nor layered prompts.'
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
    return LoadedRole(card=card, prompt=prompt, layers=layers)


def load_role_by_mode(mode: str) -> LoadedRole:
    """旧调用兼容入口；传入值不再改变主桌宠角色或表达风格。"""
    _ = mode
    return load_role(DEFAULT_ROLE)


def load_default_role() -> LoadedRole:
    return load_role(DEFAULT_ROLE)
