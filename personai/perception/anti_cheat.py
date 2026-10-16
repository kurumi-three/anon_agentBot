"""反作弊感知：识别当前窗口是否为带内核级反作弊的竞技游戏。

桌宠作为置顶悬浮窗叠在游戏之上，但**不会触发封号**——
桌宠是 overlay GUI 自动化（截屏 + PostMessage/SendInput），
不注入进程、不读内存、不修改游戏文件。ACE/Vanguard/BattlEye
检测的是外挂的进程注入和内存修改，不是桌面覆盖窗口发的消息。

此处保留「框线上传」场景的安全考虑：如果用户用框线+OCR 做竞技游戏
的自动化操作（自瞄辅助等），那违规的是操作逻辑，不是反作弊检测本身。
但那是使用场景问题而非桌宠的技术风险，所以默认不再硬拦截。

识别信号（可信度从高到低）：
  1. 进程名命中已知的 shipping client（最强信号——游戏真的在跑）
  2. 窗口标题命中游戏名（次要信号，可能只是看攻略/直播）

当 denyAntiCheat=true 时才硬拦截，默认 false 仅日志警告。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, Optional


@dataclass(frozen=True)
class AntiCheatMatch:
    engine: str
    game: str
    matched_by: Literal["title", "process"]


@dataclass(frozen=True)
class _Entry:
    game: str
    engine: str
    title_keywords: tuple[str, ...]
    processes: tuple[str, ...]


# 已知的内核级反作弊游戏清单。非内核级（CS2 / VAC）不在其列——
# 它们不会因覆盖层触发风险。需要扩展时往这里加一条即可。
ANTI_CHEAT_GAMES: tuple[_Entry, ...] = (
    _Entry(
        "三角洲行动 / Delta Force", "ACE",
        ("三角洲行动", "delta force"),
        ("deltaforceclient-win64-shipping", "deltaforceclient"),
    ),
    _Entry(
        "无畏契约 / VALORANT", "Vanguard",
        ("valorant", "无畏契约"),
        ("valorant-win64-shipping", "valorant"),
    ),
    _Entry(
        "英雄联盟 / League of Legends", "Vanguard",
        ("league of legends", "英雄联盟"),
        ("league of legends", "leagueclient"),
    ),
    _Entry(
        "绝地求生 / PUBG", "BattlEye",
        ("pubg", "绝地求生", "playerunknown's battlegrounds"),
        ("tslgame-win64-shipping", "tslgame"),
    ),
    _Entry(
        "Apex 英雄 / Apex Legends", "EasyAntiCheat",
        ("apex legends", "apex英雄"),
        ("r5apex",),
    ),
    _Entry(
        "堡垒之夜 / Fortnite", "EasyAntiCheat",
        ("fortnite", "堡垒之夜"),
        ("fortniteclient-win64-shipping", "fortniteclient"),
    ),
)

_SPLIT_RE = re.compile(r"[\\/]")
_EXE_RE = re.compile(r"\.exe$", re.IGNORECASE)


def _normalize_process(raw: str) -> str:
    """取 basename 去 .exe，统一小写。"""
    parts = _SPLIT_RE.split(raw)
    base = parts[-1] if parts else raw
    return _EXE_RE.sub("", base).strip().lower()


def detect_anti_cheat(
    window: str | None = None,
    process: str | None = None,
) -> Optional[AntiCheatMatch]:
    """命中信息；非反作弊游戏或空输入返回 None。进程命中优先（信号最强）。"""
    proc = _normalize_process(process or "")
    title = (window or "").strip().lower()

    if proc:
        for e in ANTI_CHEAT_GAMES:
            if any(proc == p or proc.startswith(p) for p in e.processes):
                return AntiCheatMatch(e.engine, e.game, "process")

    if title:
        for e in ANTI_CHEAT_GAMES:
            if any(kw.lower() in title for kw in e.title_keywords):
                return AntiCheatMatch(e.engine, e.game, "title")

    return None
