"""长期记忆管理页（设置中心子页）。

桌宠平时自动沉淀记忆（memory.py），这里给用户一个「能看、能删、能关」的入口：
- 列出所有已存记忆（按类型分组显示），可逐条删除；
- 一个「自动记忆」开关（关掉后对话不再后台抽取）；
- 「清空全部」兜底。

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

from . import memory
from . import settings_ui as sui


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
            "桌宠从过往对话自动沉淀的事实。可逐条删除，或关闭自动记忆保护隐私。"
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

    # —— 数据 ——

    def _reload(self) -> None:
        # 开关状态
        self.auto_card.setChecked(memory.is_auto_memory_enabled())

        self.list.clear()
        try:
            entries = memory.list_entries()
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "读取失败", f"无法读取记忆：{e}")
            entries = []

        last_label = None
        for entry in entries:
            # 分组小标题（不可选）
            if entry["type_label"] != last_label:
                header = QListWidgetItem(f"— {entry['type_label']} —")
                header.setFlags(Qt.ItemFlag.NoItemFlags)
                header.setForeground(Qt.GlobalColor.gray)
                self.list.addItem(header)
                last_label = entry["type_label"]

            item = QListWidgetItem(f"  {entry['title']}\n    {entry['detail']}")
            item.setData(Qt.ItemDataRole.UserRole, entry)
            self.list.addItem(item)

        total = len(entries)
        self.title.setText(f"长期记忆（共 {total} 条）")
        self.delete_btn.setEnabled(False)

    def _on_selected(self, current: QListWidgetItem | None, _previous) -> None:
        entry = current.data(Qt.ItemDataRole.UserRole) if current else None
        self.delete_btn.setEnabled(isinstance(entry, dict))

    # —— 操作 ——

    def _on_auto_toggled(self, checked: bool) -> None:
        try:
            memory.set_auto_memory_enabled(checked)
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "保存失败", str(e))
            return
        InfoBar.success(
            "自动记忆已开启" if checked else "自动记忆已关闭",
            "" if checked else "之后对话不再后台抽取。",
            parent=self, position=InfoBarPosition.TOP,
        )

    def _delete_selected(self) -> None:
        item = self.list.currentItem()
        entry = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not isinstance(entry, dict):
            return
        if QMessageBox.question(
            self, "删除记忆", f"删除这条记忆？\n\n{entry['title']}\n{entry['detail']}"
        ) != QMessageBox.StandardButton.Yes:
            return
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
        if QMessageBox.question(
            self, "清空全部记忆",
            "确定清空所有长期记忆？此操作不可撤销。\n（不影响聊天记录，只清掉沉淀的记忆。）",
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            memory.clear_all_memories()
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "清空失败", str(e))
            return
        InfoBar.success("已清空全部记忆", "", parent=self, position=InfoBarPosition.TOP)
        self._reload()
