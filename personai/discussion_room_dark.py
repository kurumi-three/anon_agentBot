"""讨论室深色桌宠风格 UI 组件（临时文件，用于测试和逐步迁移）。

包含：
- 深色调色板常量
- 气泡式 TimelineEntry
- Frameless 窗口标题栏
- 重构后的布局辅助函数

完成测试后将合并回 discussion_room.py。
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .member_avatar import MemberAvatar

# ========== 深色调色板（chat_panel 风格）==========
BG_DARKEST = "#14141c"      # 最深背景（输入框）
BG_DARK = "#20202a"         # 卡片背景/滚动区
BG_CARD = "#23232c"         # 设置面板卡片
BG_BUBBLE = "#34343f"       # 气泡/assistant 消息
BG_BUTTON = "#2a2f3d"       # 按钮背景
BG_HOVER = "#3a3a46"        # hover 态
BG_PRESSED = "#34343f"      # pressed 态
BG_SELECTED = "#263448"     # 选中态（成员列表/segmented）

BORDER_DEFAULT = "#3a3a46"  # 默认边框
BORDER_SUBTLE = "#44495a"   # 次要边框
BORDER_INPUT = "#5f6270"    # 输入框边框

TEXT_PRIMARY = "#f7f8fb"    # 标题/正文
TEXT_SECONDARY = "#aeb5c8"  # 次要文字
TEXT_MUTED = "#9aa0b2"      # 提示文字
TEXT_INPUT = "#f4f4f8"      # 输入文字

ACCENT_BLUE = "#8cb4ff"     # 蓝色点缀（主色）
ACCENT_BLUE_FOCUS = "#78b4ff"  # 聚焦蓝
ACCENT_GOLD = "#f4d06f"     # 金色强调
GOLD_BG = "#332b20"         # 金色按钮背景
GOLD_BG_HOVER = "#413523"   # 金色按钮 hover
GOLD_BORDER = "#6b5c2b"     # 金色按钮边框

STATUS_SUCCESS_BG = "#243329"
STATUS_SUCCESS_FG = "#7fe0a8"
STATUS_ERROR_BG = "#3a2428"
STATUS_ERROR_FG = "#ff6b6b"

SCROLLBAR_HANDLE = "#5a5a66"  # 滚动条滑块

# 状态 chip 色调字典（深色版）
STATUS_TONES = {
    "等待": ("#44495a", "#9aa0b2", "#5a5a66"),     # bg, fg, border
    "发言中": ("#263448", ACCENT_BLUE, "#3a4a5f"),
    "完成": (STATUS_SUCCESS_BG, STATUS_SUCCESS_FG, "#2e4938"),
    "失败": (STATUS_ERROR_BG, STATUS_ERROR_FG, "#5a3338"),
}

# Stage badge 色调字典
STAGE_TONES = {
    "prepare": (BG_BUTTON, TEXT_MUTED, BORDER_DEFAULT),
    "running": ("#263448", ACCENT_BLUE, "#3a4a5f"),
    "summary": ("#3a2f1a", "#f4d06f", "#6b5c2b"),
    "done": (STATUS_SUCCESS_BG, STATUS_SUCCESS_FG, "#2e4938"),
    "error": (STATUS_ERROR_BG, STATUS_ERROR_FG, "#5a3338"),
}


class BubbleTimelineEntry(QWidget):
    """气泡式 Timeline 条目（chat_panel 风格）。

    布局：HBox = 头像(38px) + VBox(名字 pill + 气泡 QLabel)
    气泡有成员 tint 色的 3px 左边框，最大宽度 420px，流式显示 ▍ 光标。
    """

    def __init__(self, member: dict, turn_no: int = 1, parent=None) -> None:
        super().__init__(parent)
        self._member = member
        self._turn_no = turn_no
        self._tint = member.get("tint") or ACCENT_BLUE
        self._cur_text = ""
        self.setStyleSheet("background:transparent;")
        self._build()

    def _build(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        root.setAlignment(Qt.AlignmentFlag.AlignTop)

        # 头像
        self.avatar = MemberAvatar(self._member, size=38)
        root.addWidget(self.avatar, 0, Qt.AlignmentFlag.AlignTop)

        # 右侧列：名字标签 + 气泡
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(4)

        # 名字标签（小 pill）
        name_row = QHBoxLayout()
        name_row.setContentsMargins(0, 0, 0, 0)
        name_row.setSpacing(6)
        self.name_tag = QLabel(self._member.get("name", ""))
        self.name_tag.setStyleSheet(
            f"color:{self._tint}; background:#1c1c24; border-radius:6px;"
            f"padding:2px 8px; font-size:11px; font-weight:600;"
        )
        name_row.addWidget(self.name_tag)

        if self._turn_no > 1:
            turn_label = QLabel(f"第 {self._turn_no} 次")
            turn_label.setStyleSheet(f"color:{TEXT_MUTED}; font-size:10px;")
            name_row.addWidget(turn_label)

        name_row.addStretch(1)
        col.addLayout(name_row)

        # 气泡
        self.bubble = QLabel("正在发言...")
        self.bubble.setWordWrap(True)
        self.bubble.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.bubble.setStyleSheet(
            f"background:{BG_BUBBLE}; color:#f0f0f4; padding:10px 14px;"
            f"border-radius:13px; font-size:13px; border-left:3px solid {self._tint};"
            f"max-width:420px;"
        )
        col.addWidget(self.bubble)
        root.addLayout(col, 1)

    def append_delta(self, text: str) -> None:
        """流式追加文本 + 光标。"""
        self._cur_text += text
        self.bubble.setText(self._cur_text + "▍")

    def finish(self, full: str) -> None:
        """完成,去掉光标。"""
        self.bubble.setText(full or self._cur_text)


def build_drag_bar(parent: QWidget, on_close_clicked) -> QWidget:
    """构建自定义拖拽标题栏（深色）。

    返回 drag_bar widget,调用方需要在 mousePressEvent 里检测点击区域。
    """
    drag_bar = QWidget(parent)
    drag_bar.setObjectName("dragBar")
    drag_bar.setFixedHeight(40)
    drag_bar.setStyleSheet("QWidget#dragBar{background:transparent;}")

    layout = QHBoxLayout(drag_bar)
    layout.setContentsMargins(16, 0, 12, 0)
    layout.setSpacing(0)

    title = QLabel("讨论室")
    title.setStyleSheet(f"color:{TEXT_PRIMARY}; font-size:13px; font-weight:600;")
    layout.addWidget(title)
    layout.addStretch(1)

    close_btn = QPushButton("×")
    close_btn.setFixedSize(24, 24)
    close_btn.setStyleSheet(
        f"QPushButton{{background:{BG_BUTTON}; color:{TEXT_SECONDARY}; border:none;"
        f"border-radius:12px; font-size:16px; font-weight:bold; padding:0;}}"
        f"QPushButton:hover{{background:{BG_HOVER}; color:{TEXT_PRIMARY};}}"
    )
    close_btn.clicked.connect(on_close_clicked)
    layout.addWidget(close_btn)

    return drag_bar


# ========== 样式字符串常量 ==========

CARD_BASE_STYLE = f"""
QWidget{{font-family:'Microsoft YaHei UI','Microsoft YaHei','Segoe UI';}}
QPushButton{{background:{BG_BUTTON}; color:{TEXT_SECONDARY}; border:1px solid {BORDER_SUBTLE};
border-radius:8px; padding:6px 10px; font-size:12px;}}
QPushButton:hover{{background:{BG_HOVER}; border-color:{SCROLLBAR_HANDLE};}}
QPushButton:pressed{{background:{BG_PRESSED};}}
QPushButton:disabled{{background:{BG_CARD}; color:{SCROLLBAR_HANDLE}; border-color:{BG_PRESSED};}}
QPlainTextEdit{{background:{BG_DARKEST}; color:{TEXT_INPUT}; border:1px solid {BORDER_INPUT};
border-radius:10px; padding:8px 10px; font-size:12.5px;}}
QPlainTextEdit:focus{{border-color:{ACCENT_BLUE_FOCUS};}}
QComboBox{{background:{BG_CARD}; color:{TEXT_PRIMARY}; border:1px solid {BORDER_SUBTLE};
border-radius:8px; padding:5px 9px; font-size:12px;}}
QComboBox::drop-down{{border:none;}}
QComboBox QAbstractItemView{{background:{BG_CARD}; color:{TEXT_PRIMARY};
selection-background-color:{BG_SELECTED}; border:1px solid {BORDER_SUBTLE};}}
QScrollBar:vertical{{background:transparent;width:7px;}}
QScrollBar::handle:vertical{{background:{SCROLLBAR_HANDLE};border-radius:3px;}}
"""

SEGMENTED_BUTTON_STYLE = f"""
QPushButton{{background:{BG_BUTTON}; color:{TEXT_MUTED}; border:1px solid {BORDER_DEFAULT};
border-radius:8px; padding:6px 12px; font-size:12px;}}
QPushButton:hover{{background:{BG_HOVER};}}
QPushButton:checked{{background:{BG_SELECTED}; color:{ACCENT_BLUE}; border-color:#3a4a5f;}}
"""

START_BUTTON_STYLE = f"""
QPushButton{{background:{GOLD_BG}; color:{ACCENT_GOLD}; border:1px solid {GOLD_BORDER};
border-radius:9px; padding:8px; font-size:13px; font-weight:600;}}
QPushButton:hover{{background:{GOLD_BG_HOVER}; color:{ACCENT_GOLD};}}
QPushButton:pressed{{background:#2a2316;}}
QPushButton:disabled{{background:{BG_CARD}; color:{SCROLLBAR_HANDLE}; border-color:{BG_PRESSED};}}
"""

SMALL_BUTTON_STYLE = f"""
QPushButton{{background:{BG_BUTTON}; color:{TEXT_MUTED}; font-size:11px; padding:4px 8px;
border:1px solid {BORDER_DEFAULT}; border-radius:7px;}}
QPushButton:hover{{background:{BG_PRESSED};}}
"""
