"""把本地免打扰状态应用到主桌宠和后台感知。"""
from __future__ import annotations

from typing import Any

from personai.perception.desktop_privacy import PrivacyState


class PrivacyCoordinator:
    def __init__(self, *, pet: Any, vision_watcher: Any) -> None:
        self._pet = pet
        self._vision = vision_watcher
        self._fullscreen = False
        self._hidden_revision: int | None = None

    def on_privacy(self, state: PrivacyState) -> None:
        self._vision.set_paused(state.pause_capture)
        if state.hide_pet:
            if self._fullscreen:
                return
            self._fullscreen = True
            if getattr(self._pet, "_force_visible", False) or not self._pet.isVisible():
                return
            self._hidden_revision = self._pet._visibility_revision
            self._pet.hide()
        elif self._fullscreen:
            self._fullscreen = False
            # 只恢复本次自动隐藏的窗口；期间用户手动隐藏/显示都优先。
            if self._hidden_revision is not None and self._hidden_revision == self._pet._visibility_revision:
                self._pet.show()
            self._hidden_revision = None
            self._pet._force_visible = False
