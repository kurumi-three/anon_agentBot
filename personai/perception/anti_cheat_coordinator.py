"""反作弊命中时的联动决策(从 app.run 的闭包提取,依赖注入便于测试)。

命中内核级反作弊游戏(仅进程级命中,标题命中已在服务层过滤)时:
- 必做:暂停截图——防止游戏画面被送去 AI,隐私 + 封号双保险;
- 可选:隐藏桌宠(app-config `antiCheatAutoHidePet`,默认关)。桌宠是
  overlay,不注入不读内存,不会触发封号,所以默认不躲;
- 解除时只恢复「被反作弊藏起来的」,用户自己隐藏的不擅自弹出来。

这段逻辑是隐私/封号防线,原先以闭包形式住在 app.run() 里无法单测。
"""
from __future__ import annotations

from typing import Any, Callable, Optional

from personai.config import load_app_config
from personai.common.log import get_logger

_log = get_logger("anti_cheat_coordinator")


class AntiCheatCoordinator:
    """把 env_awareness 的命中/解除事件翻译成 截图暂停 + 桌宠显隐 联动。"""

    def __init__(
        self,
        *,
        pet: Any,
        vision_watcher: Any,
        workspace_manager: Any,
        load_config: Callable[[], dict] = load_app_config,
    ) -> None:
        self._pet = pet
        self._vision = vision_watcher
        self._workspaces = workspace_manager
        self._load_config = load_config
        self._hidden_by_anti_cheat = False

    @property
    def hidden_by_anti_cheat(self) -> bool:
        return self._hidden_by_anti_cheat

    def on_anti_cheat(self, active: bool, match: Optional[Any]) -> None:
        """EnvAwarenessService 的回调。match 需有 .game/.engine(仅用于日志)。"""
        if active and match is not None:
            self._on_hit(match)
        else:
            self._on_clear()

    def _on_hit(self, match: Any) -> None:
        self._vision.set_paused(True)
        if not bool(self._load_config().get("antiCheatAutoHidePet", False)):
            _log.info(
                f"反作弊命中 {match.game} ({match.engine})：已暂停截图；"
                "antiCheatAutoHidePet 未开启，桌宠保持显示"
            )
            return
        # 用户刚点过「显示桌宠」时尊重强制可见，避免连点后以为修好了又被藏掉
        if getattr(self._pet, "_force_visible", False):
            _log.info(
                f"反作弊命中 {match.game} ({match.engine})，"
                "但用户强制显示桌宠，本次不自动隐藏"
            )
            return
        _log.info(f"反作弊命中 {match.game} ({match.engine})，隐藏桌宠")
        self._pet.hide()
        self._workspaces.hide_all()
        self._hidden_by_anti_cheat = True

    def _on_clear(self) -> None:
        _log.info("反作弊解除，恢复截图")
        self._vision.set_paused(False)
        # 只把「被反作弊藏起来的」恢复；用户自己隐藏的不要擅自弹出来
        if not self._hidden_by_anti_cheat:
            return
        self._hidden_by_anti_cheat = False
        if hasattr(self._pet, "_force_visible"):
            self._pet._force_visible = False
        self._pet.show()
        self._workspaces.show_all()
