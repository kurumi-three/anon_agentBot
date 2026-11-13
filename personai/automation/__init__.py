"""UI 自动化模块（游戏自动游玩等场景）。

分层：
- Phase 0 只读：window_control / screen_capture / galgame_detector（OCR 在核心的 perception.ocr_service）
- Phase 1 写操作：safety_guard / input_sender / tools（默认关闭）
- Phase 2 状态机：player.GalgamePlayer（截图→判定→决策→点击循环）

子模块按需 import：window_control 依赖 pywin32，OCR 依赖 rapidocr，
在这里一律不做顶层 import，缺依赖时不影响主程序启动。
"""
from __future__ import annotations

from .types import (
    ClickTarget,
    GameState,
    OCRResult,
    WindowHandle,
)

__all__ = [
    "ClickTarget",
    "GameState",
    "OCRResult",
    "WindowHandle",
]
