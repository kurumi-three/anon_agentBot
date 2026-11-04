"""桌宠互聊（借鉴 HanaAgent 的 agent-phone）：空闲时两个帮手自发闲聊几句。

走当前顺序任务引擎（kind="casual"）——会话会正常入库并在像素
办公室里演出（起身围坐、打字机气泡），但**不落决策卡**：闲聊不是知识。

护栏（防刷屏也防烧 token）：
  - 只在空闲时聊（没有任务在跑）
  - 间隔 `petChat.intervalMinutes`（默认 45 分钟，带 ±20% 抖动）
  - 每天最多 `petChat.dailyCap` 场（默认 8）
  - 每场 max_turns=1：协调器点两人各说一轮就收，短平快

开关：app-config `petChat.enabled`，默认 true。
"""
from __future__ import annotations

import json
import random
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import QObject, QTimer

from personai.workspace import task_service
from personai.workspace import members as members_store
from ..config import atomic_write_json, get_personai_dir, load_app_config
from personai.common.log import get_logger

_log = get_logger("services.pet_chat")

_CHECK_INTERVAL_MS = 60_000  # 每分钟看一眼「该不该聊」；真正的频率由 interval 控制

# 没有任何近期工作可聊时的兜底话题池
_FALLBACK_TOPICS = [
    "今天办公室里有什么值得记一笔的小事",
    "最近干活时踩过的一个小坑,提醒一下同事",
    "如果给咱们的工作流程改进一件小事,你会改什么",
    "最近学到的一个好用的小技巧",
]


def _load_pet_chat_config() -> dict[str, Any]:
    cfg = load_app_config().get("petChat")
    if not isinstance(cfg, dict):
        cfg = {}
    interval = cfg.get("intervalMinutes")
    try:
        interval = int(interval) if interval is not None else 45
    except (TypeError, ValueError):
        interval = 45
    cap = cfg.get("dailyCap")
    try:
        cap = int(cap) if cap is not None else 8
    except (TypeError, ValueError):
        cap = 8
    return {
        "enabled": bool(cfg.get("enabled", True)),
        "interval_minutes": max(5, min(interval, 24 * 60)),
        "daily_cap": max(1, min(cap, 48)),
    }


def _state_path() -> Path:
    return get_personai_dir() / "pet-chat-state.json"


def load_chat_state(path: Optional[Path] = None) -> dict[str, Any]:
    p = path or _state_path()
    try:
        data = json.loads(p.read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def save_chat_state(state: dict[str, Any], path: Optional[Path] = None) -> None:
    atomic_write_json(path or _state_path(), state)


def chat_due(
    state: dict[str, Any],
    *,
    now: Optional[datetime] = None,
    interval_minutes: int,
    daily_cap: int,
    jitter: float = 0.0,
) -> bool:
    """按上次时间 + 当日配额判断这次该不该聊。jitter 为固定偏移比例(测试用 0)。"""
    current = now or datetime.now()
    today = current.strftime("%Y-%m-%d")
    if str(state.get("date") or "") == today and int(state.get("count") or 0) >= daily_cap:
        return False
    last_raw = str(state.get("lastAt") or "")
    if not last_raw:
        return True
    try:
        last = datetime.fromisoformat(last_raw)
    except ValueError:
        return True
    wait_minutes = interval_minutes * (1.0 + jitter)
    return (current - last).total_seconds() >= wait_minutes * 60


def record_chat(state: dict[str, Any], *, now: Optional[datetime] = None) -> dict[str, Any]:
    current = now or datetime.now()
    today = current.strftime("%Y-%m-%d")
    if str(state.get("date") or "") != today:
        state["date"] = today
        state["count"] = 0
    state["count"] = int(state.get("count") or 0) + 1
    state["lastAt"] = current.isoformat(timespec="seconds")
    return state


def pick_participants(members: list[dict]) -> list[dict]:
    """随机抽两个帮手。不足两人返回空（互聊至少要俩）。"""
    pool = [m for m in members if isinstance(m, dict) and m.get("id")]
    if len(pool) < 2:
        return []
    return random.sample(pool, 2)


def build_casual_topic() -> str:
    """从最近的工作痕迹里挑个由头；没有就用兜底话题池。"""
    seeds: list[str] = []
    try:
        for task in task_service.list_tasks():
            if str(task.get("status") or "") == "done" and task.get("title"):
                seeds.append(f"最近完成的「{str(task['title'])[:30]}」干得怎么样")
    except Exception:  # noqa: BLE001
        pass
    try:
        from personai.memory import decision_cards

        for card in decision_cards.list_cards(limit=5):
            title = str(card.get("title") or "").strip()
            if title:
                seeds.append(f"围绕之前定下的「{title[:30]}」再闲聊两句")
    except Exception:  # noqa: BLE001
        pass
    seeds.extend(_FALLBACK_TOPICS)
    base = random.choice(seeds)
    return (
        f"[办公室闲聊] {base}。"
        "口吻放松自然,每人一两句话就好,不用列条目、不用给方案,聊完即散。"
    )


class PetChatService(QObject):
    """互聊心跳。start() 后每分钟判定一次；命中条件就开一场 casual 讨论。"""

    def __init__(self, workspace_manager: Any, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._workspace = workspace_manager
        self._timer: Optional[QTimer] = None
        self._handle: Any = None  # 正在进行的闲聊句柄（同一时间最多一场）
        self._jitter = random.uniform(-0.2, 0.2)  # 本次会话期的固定抖动

    def start(self) -> None:
        cfg = _load_pet_chat_config()
        # 定时器始终启动,enabled 在每轮 _tick 重查:设置页开/关立即生效
        _log.info(
            "桌宠互聊心跳启动：约每 %d 分钟一场，每天最多 %d 场（当前%s）",
            cfg["interval_minutes"],
            cfg["daily_cap"],
            "开启" if cfg["enabled"] else "关闭",
        )
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(_CHECK_INTERVAL_MS)

    def stop(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        if self._handle is not None:
            try:
                self._handle.cancel()
            except Exception:  # noqa: BLE001
                pass
            self._handle = None

    # ── 判定 + 开聊 ──

    def _tick(self) -> None:
        try:
            if self._handle is not None:
                return  # 上一场还没散
            cfg = _load_pet_chat_config()
            if not cfg["enabled"]:
                return  # 运行中被用户关掉,立即生效
            if self._workspace is not None and self._workspace.has_running_tasks():
                return  # 有正事在干,不闲聊
            state = load_chat_state()
            if not chat_due(
                state,
                interval_minutes=cfg["interval_minutes"],
                daily_cap=cfg["daily_cap"],
                jitter=self._jitter,
            ):
                return
            participants = pick_participants(members_store.list_members())
            if not participants:
                return
            self._start_chat(participants, state)
        except Exception:  # noqa: BLE001 — 心跳绝不能被单轮异常打死
            _log.warning("互聊判定异常，跳过本轮", exc_info=True)

    def _start_chat(self, participants: list[dict], state: dict[str, Any]) -> None:
        from personai.agent.collaboration_events import DiscussionEvents
        from personai.agent.collaboration_sessions import create_persisted_events
        from personai.agent.execution import run_task_execution

        topic = build_casual_topic()
        names = "、".join(str(p.get("name") or "?") for p in participants)
        _log.info("互聊开场：%s → %s", names, topic[:50])

        def on_finished() -> None:
            self._handle = None

        def on_error(message: str) -> None:
            _log.warning("互聊出错：%s", message)

        # 先记账再开聊：即使这场失败也占当日名额，防止错误循环烧配额
        record_chat(state)
        save_chat_state(state)
        self._jitter = random.uniform(-0.2, 0.2)  # 下一场换个抖动,别踩固定节拍
        events, session_id = create_persisted_events(
            topic=topic,
            participants=participants,
            events=DiscussionEvents(on_error=on_error, on_finished=on_finished),
            kind="casual",
            workspace_id="pet-chat",
        )
        self._handle = run_task_execution(
            topic,
            participants,
            events,
            workspace_id="pet-chat",
            session_id=session_id,
        )
