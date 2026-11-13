"""UI 自动化核心数据类型。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Optional

# The OCR service is core (screen sensing uses it too); its result type is
# re-exported here so Gal code keeps one import place.
from personai.perception.ocr_service import OCRResult  # noqa: F401


@dataclass(frozen=True)
class WindowHandle:
    """窗口句柄信息（Windows HWND 的封装）。"""

    hwnd: int
    title: str
    process: str
    x: int
    y: int
    width: int
    height: int

    @property
    def rect(self) -> tuple[int, int, int, int]:
        """返回 (x, y, width, height)。"""
        return (self.x, self.y, self.width, self.height)

    def to_absolute(self, rel_x: float, rel_y: float) -> tuple[int, int]:
        """相对坐标 (0.0-1.0) 转绝对屏幕坐标。"""
        return (
            int(self.x + rel_x * self.width),
            int(self.y + rel_y * self.height),
        )


@dataclass(frozen=True)
class ClickTarget:
    """点击目标（相对窗口的坐标）。"""

    x: int  # 窗口客户区内的 x 坐标
    y: int  # 窗口客户区内的 y 坐标
    description: str = ""  # 人类可读描述（如"继续按钮"）


GameState = Literal["dialogue", "choice", "cg", "menu", "stuck", "unknown"]
"""游戏状态枚举：
- dialogue: 对话界面（底部文字框，等待点击继续）
- choice: 选项界面（多个选项待选择）
- cg: CG/过场动画
- menu: 存档/设置菜单
- stuck: 卡死/无响应
- unknown: 无法识别
"""
