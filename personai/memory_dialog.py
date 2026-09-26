"""长期记忆管理页（设置中心子页）。

桌宠平时自动沉淀记忆（memory.py）与对话习惯（conversation_habits.py），
这里给用户一个「能看、能删、能关」的入口：
- 列出所有已存记忆与习惯（按类型分组显示），可逐条删除；
- 两个独立开关：「自动记忆」（记事实）与「对话习惯」（记怎么跟你说话）；
- 「清空全部」兜底。

两个开关分开，是因为想要事实记忆但不想被揣摩性格是合理诉求。

底座对所有记忆一视同仁，这里不出现任何具体领域名词。
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QListWidgetItem,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from qfluentwidgets import (
    CaptionLabel,
    FluentIcon as FIF,
    InfoBar,
    InfoBarPosition,
    ListWidget,
    PushButton,
    SubtitleLabel,
    SwitchSettingCard,
)

from . import conversation_habits
from . import memory
from . import settings_ui as sui

# 习惯条目在列表里的分组名，同时用作删除时的路由标记
_HABIT_GROUP = "对话习惯"


class MemoryPage(QWidget):
    """查看 / 删除长期记忆 + 自动记忆开关。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._build_ui()
        self._reload()
        self.setObjectName("memoryPage")

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(*sui.page_margins())
        root.setSpacing(sui.page_spacing())

        self.title = SubtitleLabel("长期记忆")
        root.addWidget(self.title)

        hint = CaptionLabel(
            "桌宠从过往对话自动沉淀的事实，以及它学到的「你希望它怎么说话」。"
            "可逐条删除，或关闭自动学习保护隐私。"
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

        self.auto_card = SwitchSettingCard(
            FIF.HISTORY,
            "自动记忆",
            "开启后每轮对话会在后台抽取值得长期记住的事实；关闭则不再自动记录。",
        )
        self.auto_card.checkedChanged.connect(self._on_auto_toggled)
        root.addWidget(self.auto_card)

        self.habits_card = SwitchSettingCard(
            FIF.PEOPLE,
            "对话习惯",
            "学习你希望它怎么说话（回复长短、语气、要不要每次确认）。"
            "你明说的要求一次就生效，靠推断的要出现两次才作数。",
        )
        self.habits_card.checkedChanged.connect(self._on_habits_toggled)
        root.addWidget(self.habits_card)

        list_panel = QWidget()
        list_panel.setObjectName("memoryListPanel")
        list_panel.setStyleSheet(sui.panel_qss("memoryListPanel"))
        list_l = QVBoxLayout(list_panel)
        list_l.setContentsMargins(10, 10, 10, 10)
        list_l.setSpacing(0)
        self.list = ListWidget()
        self.list.currentItemChanged.connect(self._on_selected)
        self.list.setStyleSheet(sui.list_widget_qss())
        list_l.addWidget(self.list)
        root.addWidget(list_panel, 1)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.delete_btn = PushButton(FIF.DELETE, "删除选中")
        self.delete_btn.setEnabled(False)
        self.delete_btn.clicked.connect(self._delete_selected)
        self.clear_btn = PushButton("清空全部")
        self.clear_btn.clicked.connect(self._clear_all)
        self.reload_btn = PushButton(FIF.SYNC, "刷新")
        self.reload_btn.clicked.connect(self._reload)
        btns.addWidget(self.delete_btn)
        btns.addWidget(self.clear_btn)
        btns.addWidget(self.reload_btn)
        btns.addStretch(1)
        root.addLayout(btns)

    # —— 主题安全的确认/错误弹窗 ——

    @staticmethod
    def _confirm_dialog(title: str, message: str) -> bool:
        """手动构造 QMessageBox 并附加色样，避免 FluentWindow 深色主题下文字不可见。"""
        from PySide6.QtWidgets import QMessageBox

        dialog = QMessageBox()
        dialog.setWindowTitle(title)
        dialog.setIcon(QMessageBox.Icon.Question)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(message)
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        dialog.setDefaultButton(QMessageBox.StandardButton.No)
        dialog.setStyleSheet(
            "QMessageBox{background:#2d2d30;color:#e8eaed}"
            "QMessageBox QLabel{color:#e8eaed}"
            "QMessageBox QPushButton{min-width:72px;min-height:28px;border:1px solid #5a5a5e;"
            "border-radius:4px;background:#3c3c3c;color:#e8eaed;padding:0 16px}"
            "QMessageBox QPushButton:hover{background:#505050;border-color:#7a7a7e}"
        )
        return dialog.exec() == QMessageBox.StandardButton.Yes

    @staticmethod
    def _error_dialog(title: str, message: str) -> None:
        """手动构造 QMessageBox.critical 替代，避免深色主题下文字不可见。"""
        from PySide6.QtWidgets import QMessageBox

        dialog = QMessageBox()
        dialog.setWindowTitle(title)
        dialog.setIcon(QMessageBox.Icon.Critical)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(message)
        dialog.setStandardButtons(QMessageBox.StandardButton.Ok)
        dialog.setDefaultButton(QMessageBox.StandardButton.Ok)
        dialog.setStyleSheet(
            "QMessageBox{background:#2d2d30;color:#e8eaed}"
            "QMessageBox QLabel{color:#e8eaed}"
            "QMessageBox QPushButton{min-width:72px;min-height:28px;border:1px solid #5a5a5e;"
            "border-radius:4px;background:#3c3c3c;color:#e8eaed;padding:0 16px}"
            "QMessageBox QPushButton:hover{background:#505050;border-color:#7a7a7e}"
        )
        dialog.exec()

    def _reload(self) -> None:
        # 开关状态
        self.auto_card.setChecked(memory.is_auto_memory_enabled())
        self.habits_card.setChecked(conversation_habits.is_enabled())

        self.list.clear()

        # 习惯排在最前:它直接影响每一句回复,比事实更该被看见
        try:
            habits = conversation_habits.list_entries()
        except Exception as e:  # noqa: BLE001
            self._error_dialog("读取失败", f"无法读取对话习惯：{e}")
            habits = []

        if habits:
            self._add_header(_HABIT_GROUP)
            for habit in habits:
                entry = dict(habit)
                entry["group"] = _HABIT_GROUP
                item = QListWidgetItem(f"  {entry['title']}\n    {entry['detail']}")
                item.setData(Qt.ItemDataRole.UserRole, entry)
                if not entry.get("active"):
                    item.setForeground(Qt.GlobalColor.gray)
                self.list.addItem(item)

        try:
            entries = memory.list_entries()
        except Exception as e:  # noqa: BLE001
            self._error_dialog("读取失败", f"无法读取记忆：{e}")
            entries = []

        last_label = None
        for entry in entries:
            # 分组小标题（不可选）
            if entry["type_label"] != last_label:
                self._add_header(entry["type_label"])
                last_label = entry["type_label"]

            item = QListWidgetItem(f"  {entry['title']}\n    {entry['detail']}")
            item.setData(Qt.ItemDataRole.UserRole, entry)
            self.list.addItem(item)

        total = len(entries) + len(habits)
        self.title.setText(f"长期记忆（共 {total} 条）")
        self.delete_btn.setEnabled(False)

    def _add_header(self, label: str) -> None:
        header = QListWidgetItem(f"— {label} —")
        header.setFlags(Qt.ItemFlag.NoItemFlags)
        header.setForeground(Qt.GlobalColor.gray)
        self.list.addItem(header)

    def _on_selected(self, current: QListWidgetItem | None, _previous) -> None:
        entry = current.data(Qt.ItemDataRole.UserRole) if current else None
        self.delete_btn.setEnabled(isinstance(entry, dict))

    # —— 操作 ——

    def _on_auto_toggled(self, checked: bool) -> None:
        try:
            memory.set_auto_memory_enabled(checked)
        except Exception as e:  # noqa: BLE001
            self._error_dialog("保存失败", str(e))
            return
        InfoBar.success(
            "自动记忆已开启" if checked else "自动记忆已关闭",
            "" if checked else "之后对话不再后台抽取。",
            parent=self, position=InfoBarPosition.TOP,
        )

    def _on_habits_toggled(self, checked: bool) -> None:
        try:
            conversation_habits.set_enabled(checked)
        except Exception as e:  # noqa: BLE001
            self._error_dialog("保存失败", str(e))
            return
        InfoBar.success(
            "对话习惯已开启" if checked else "对话习惯已关闭",
            "" if checked else "已学到的习惯不再影响回复，也不再学新的。",
            parent=self, position=InfoBarPosition.TOP,
        )
        self._reload()

    def _delete_selected(self) -> None:
        item = self.list.currentItem()
        entry = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not isinstance(entry, dict):
            return
        answer = self._confirm_dialog(
            "删除记忆", f"删除这条记忆？\n\n{entry['title']}\n{entry['detail']}"
        )
        if answer is not True:
            return
        if entry.get("group") == _HABIT_GROUP:
            ok = conversation_habits.delete_entry(entry["key"])
        else:
            ok = memory.delete_entry(
                entry["bucket"], key=entry.get("key"), index=entry.get("index")
            )
        if ok:
            InfoBar.success("已删除", "", parent=self, position=InfoBarPosition.TOP)
        else:
            InfoBar.warning(
                "没找到这条", "可能已变动，已刷新。", parent=self,
                position=InfoBarPosition.TOP,
            )
        self._reload()

    def _clear_all(self) -> None:
        if self._confirm_dialog(
            "清空全部记忆",
            "确定清空所有长期记忆和对话习惯？此操作不可撤销。\n"
            "（不影响聊天记录，只清掉沉淀的记忆。）",
        ) is not True:
            return
        try:
            memory.clear_all_memories()
            conversation_habits.clear_all()
        except Exception as e:  # noqa: BLE001
            self._error_dialog("清空失败", str(e))
            return
        InfoBar.success("已清空全部记忆", "", parent=self, position=InfoBarPosition.TOP)
        self._reload()
