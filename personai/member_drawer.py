"""成员抽屉面板（工作模式入口）。

列出所有讨论成员，点「放到桌面」就在桌面生成一只对应的 AgentPet。生成后用户
可拖动、从连接点拉线让两只讨论。成员的增删改沿用圆桌讨论窗的 MemberEditDialog。

最小闭环：先用「点击生成」。真正的拖拽手感（QDrag）作为后续增强。
"""
from __future__ import annotations

from PySide6.QtCore import Qt, QPoint, QSize
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import members as members_store
from .member_edit_dialog import MemberEditDialog
from .member_avatar import MemberAvatar
from .provider_client import load_providers


class MemberDrawer(QDialog):
    """成员抽屉：列出成员、放到桌面生成桌宠、增删改成员。"""

    def __init__(self, manager, parent=None) -> None:
        super().__init__(parent)
        self._manager = manager
        self._members: list[dict] = []
        self.setWindowTitle("工作区 · 成员")
        self.setMinimumSize(360, 480)
        self._build_ui()
        self._reload()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        title = QLabel("把成员放到桌面")
        title.setStyleSheet("font-weight:600; font-size:14px;")
        root.addWidget(title)
        hint = QLabel(
            "点「放到桌面」生成一只桌宠；从右侧圆点拉线到另一只桌宠即开始讨论,"
            "拉线到任务卡则把它挂到任务上——连 1 只独立执行,连多只圆桌讨论。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#999; font-size:11px;")
        root.addWidget(hint)

        self.summary = QLabel("")
        self.summary.setStyleSheet("color:#b6bdc8; font-size:11px;")
        root.addWidget(self.summary)

        self.list = QListWidget()
        self.list.setIconSize(self.list.iconSize())
        self.list.itemDoubleClicked.connect(lambda _i: self._spawn_selected())
        self.list.currentItemChanged.connect(lambda _cur, _prev: self._update_actions())
        self.list.setStyleSheet(
            "QListWidget{background:#181820; color:#e8e8ef; border:1px solid #30303a;"
            "border-radius:8px; outline:none;}"
            "QListWidget::item{border-bottom:1px solid #24242d;}"
            "QListWidget::item:selected{background:#263244;}"
        )
        root.addWidget(self.list, 1)

        btns = QHBoxLayout()
        self.spawn_btn = QPushButton("放到桌面")
        self.spawn_btn.clicked.connect(self._spawn_selected)
        self.task_btn = QPushButton("新建任务卡")
        self.task_btn.setStyleSheet(
            "QPushButton{background:#332b20; color:#f4d06f; border:1px solid #6b5c2b;"
            "border-radius:7px; padding:5px 10px; font-size:12px; font-weight:600;}"
            "QPushButton:hover{background:#413523;}"
        )
        self.task_btn.clicked.connect(self._create_task_card)
        self.add_btn = QPushButton("新增")
        self.add_btn.clicked.connect(self._add_member)
        self.edit_btn = QPushButton("编辑")
        self.edit_btn.clicked.connect(self._edit_member)
        self.del_btn = QPushButton("删除")
        self.del_btn.clicked.connect(self._remove_member)
        btns.addWidget(self.spawn_btn)
        btns.addWidget(self.task_btn)
        btns.addWidget(self.add_btn)
        btns.addWidget(self.edit_btn)
        btns.addWidget(self.del_btn)
        root.addLayout(btns)
        self._update_actions()

    def _reload(self) -> None:
        selected_id = None
        if self.list.currentItem() is not None:
            selected_id = self.list.currentItem().data(Qt.ItemDataRole.UserRole)
        self._members = members_store.list_members()
        self.list.clear()
        active_count = 0
        selected_row = 0
        for m in self._members:
            on_desktop = self._manager.has_pet(m["id"]) if self._manager else False
            if on_desktop:
                active_count += 1
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, m["id"])
            item.setSizeHint(QSize(0, 78))
            self.list.addItem(item)
            self.list.setItemWidget(item, self._make_member_row(m, on_desktop))
            if selected_id == m["id"]:
                selected_row = self.list.count() - 1
        if self.list.count():
            self.list.setCurrentRow(selected_row)
        self.summary.setText(f"桌面上 {active_count} / 共 {len(self._members)} 个成员")
        self._update_actions()

    def _make_member_row(self, member: dict, on_desktop: bool) -> QWidget:
        row = QWidget()
        row.setStyleSheet("background:transparent;")
        layout = QHBoxLayout(row)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(8)

        layout.addWidget(MemberAvatar(member, size=48))

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(3)
        name = QLabel(member.get("name", ""))
        name.setStyleSheet("color:#f0f2f7; font-size:12.5px; font-weight:600;")
        provider = QLabel(self._provider_label(member.get("providerId", "")))
        provider.setStyleSheet("color:#8e94a6; font-size:11px;")
        text_col.addWidget(name)
        text_col.addWidget(provider)
        layout.addLayout(text_col, 1)

        status = QLabel("已在桌面" if on_desktop else "可放置")
        status.setStyleSheet(
            "background:#243329; color:#7fe0a8; border:1px solid #355c42;"
            "border-radius:8px; padding:3px 8px; font-size:11px;"
            if on_desktop
            else "background:#252936; color:#aeb5c8; border:1px solid #44495a;"
            "border-radius:8px; padding:3px 8px; font-size:11px;"
        )
        layout.addWidget(status)

        spawn = QPushButton("放到桌面" if not on_desktop else "已放置")
        spawn.setEnabled(not on_desktop and self._manager is not None)
        spawn.setStyleSheet(
            "QPushButton{background:#263448; color:#8cb4ff; border:none;"
            "border-radius:8px; padding:5px 10px; font-size:11.5px;}"
            "QPushButton:hover{background:#31435c;}"
            "QPushButton:disabled{background:#222831; color:#5a6f99;}"
        )
        spawn.clicked.connect(lambda _checked=False, member_id=member["id"]: self._spawn_member_id(member_id))
        layout.addWidget(spawn)
        return row

    def _provider_label(self, provider_id: str) -> str:
        if not provider_id:
            return "默认模型"
        for p in load_providers():
            if p.id == provider_id:
                return f"模型：{p.name}"
        return "默认模型"

    def _update_actions(self) -> None:
        if not hasattr(self, "spawn_btn"):
            return
        m = self._selected()
        has_selection = m is not None
        on_desktop = bool(
            has_selection and self._manager is not None and self._manager.has_pet(m["id"])
        )
        self.spawn_btn.setEnabled(has_selection and not on_desktop and self._manager is not None)
        self.spawn_btn.setText("已在桌面" if on_desktop else "放到桌面")
        self.edit_btn.setEnabled(has_selection)
        self.del_btn.setEnabled(has_selection)

    def _selected(self) -> dict | None:
        item = self.list.currentItem()
        if not item:
            return None
        mid = item.data(Qt.ItemDataRole.UserRole)
        return next((m for m in self._members if m["id"] == mid), None)

    def _spawn_selected(self) -> None:
        m = self._selected()
        if not m:
            QMessageBox.information(self, "选择成员", "先在列表里选一个成员。")
            return
        self._spawn_member(m)

    def _spawn_member_id(self, member_id: str) -> None:
        m = next((item for item in self._members if item["id"] == member_id), None)
        if m is not None:
            self._spawn_member(m)

    def _spawn_member(self, m: dict) -> None:
        if self._manager is None:
            return
        pet = self._manager.spawn_pet(m)
        if pet is None:
            QMessageBox.information(self, "已在桌面", f"「{m['name']}」已经在桌面上了。")
            return
        self._reload()

    def _create_task_card(self) -> None:
        """在桌面新建一张空任务卡,用户直接在卡上写任务。"""
        if self._manager is None:
            return
        self._manager.create_task_card()

    def _add_member(self) -> None:
        if MemberEditDialog(self).exec():
            self._reload()

    def _edit_member(self) -> None:
        m = self._selected()
        if not m:
            return
        if MemberEditDialog(self, m).exec():
            self._reload()

    def _remove_member(self) -> None:
        m = self._selected()
        if not m:
            return
        if QMessageBox.question(
            self, "删除成员", f"删除成员「{m['name']}」？"
        ) != QMessageBox.StandardButton.Yes:
            return
        members_store.remove_member(m["id"])
        self._reload()
