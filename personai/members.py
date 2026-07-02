"""讨论成员（领域无关）。

多 AI 讨论里，每个「成员」是一个带独立视角/立场的发言者：有名字、一段
persona（它在讨论里代表什么立场、关注什么），并可挂一个**已配置的模型**
（providerId，空=用默认模型）。成员与角色卡（roles/）解耦——角色卡是桌宠
平时的人设，成员是专为「圆桌讨论」准备的发言角色，所以同一场讨论里能让
不同立场各挂不同模型、互相唱对台戏。

存储：`.personai/discussion-members.json`
  {"members": [{"id", "name", "persona", "providerId", "createdAt"}]}

底座对所有成员一视同仁，这里不出现任何具体领域名词。
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .config import get_personai_dir

_save_lock = threading.Lock()

# 成员形象类型。底座不带任何角色素材，形象 100% 由用户在 UI 里配置；
# 没配图时回退到 placeholder（染色占位头像），保证永远有个像样的形象。
AVATAR_KINDS = ("placeholder", "image", "gif", "spritesheet")

# 给默认成员循环分配的主题色（与 discussion_window 的气泡配色呼应）。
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

# 首次使用时播下的中性默认成员——不绑定任何领域，纯讨论立场。
_DEFAULT_MEMBERS = [
    {
        "name": "提案者",
        "persona": "你主动提出具体方案和落地步骤，倾向于把问题往前推进。"
        "给出可执行的建议，并说明理由，但保持开放、欢迎被质疑。",
    },
    {
        "name": "质疑者",
        "persona": "你负责挑毛病：找出方案里的风险、边界情况、隐藏成本和未被验证的假设。"
        "对事不对人，质疑要具体、有依据，不为反对而反对。",
    },
    {
        "name": "权衡者",
        "persona": "你站在中间，比较不同观点的利弊，关注可行性与取舍，"
        "尝试在分歧中找出务实、平衡的落点。",
    },
]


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
    path = _store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(store, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(path)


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
    """返回成员列表（id/name/persona/providerId/createdAt）。

    若从未配置过任何成员，自动播下一组中性默认成员并落盘，保证讨论开箱即用。
    """
    store = _load()
    if not store["members"]:
        seed_default_members()
        store = _load()
    return list(store["members"])


def get_member(member_id: str) -> Optional[dict]:
    for m in _load()["members"]:
        if m["id"] == member_id:
            return m
    return None


def seed_default_members() -> None:
    """仅在当前没有任何成员时，写入默认成员。已有成员则什么都不做。"""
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
    """新增一个讨论成员。name 为空则抛 ValueError。"""
    display = (name or "").strip()
    if not display:
        raise ValueError("成员名字不能为空。")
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
    """更新成员字段（仅更新非 None 的项）。id 不存在返回 False。"""
    with _save_lock:
        store = _load()
        for m in store["members"]:
            if m["id"] == member_id:
                if name is not None:
                    new_name = name.strip()
                    if not new_name:
                        raise ValueError("成员名字不能为空。")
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
    """删除一个成员。"""
    with _save_lock:
        store = _load()
        store["members"] = [m for m in store["members"] if m["id"] != member_id]
        _save(store)
