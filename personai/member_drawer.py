"""帮手抽屉面板。

列出所有能力帮手，点「放到桌面」就在桌面生成一只对应的 AgentPet。生成后用户
可拖动、从连接点拉线让两只协作，或把帮手挂到委托卡上执行。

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
    """帮手抽屉：列出帮手、放到桌面生成桌宠、增删改帮手。"""

    def __init__(self, manager, parent=None) -> None:
        super().__init__(parent)
        self._manager = manager
        self._members: list[dict] = []
        self.setWindowTitle("任务画布")
        self.setMinimumSize(430, 620)
        self._build_ui()
        self._reload()

    def _build_ui(self) -> None:
        self.setStyleSheet(
            "QDialog{background:#111118;}"
            "QLabel{color:#d8d0df; font-family:'Microsoft YaHei UI','Microsoft YaHei','Segoe UI';}"
            "QPushButton{background:#17131f; color:#cfc6d6; border:1px solid #3b304a;"
            "border-radius:7px; padding:5px 10px; font-size:12px;}"
            "QPushButton:hover{background:#211b2a; color:#f8edf6; border-color:#d06fa9;}"
            "QPushButton:disabled{color:#6f637b; border-color:#30303a;}"
        )
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        title = QLabel("桌面工作区")
        title.setStyleSheet("font-weight:600; font-size:14px;")
        root.addWidget(title)
        hint = QLabel(
            "把帮手放到桌面，再拖到委托卡上挂载。委托卡可以从下方收纳和找回。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#999; font-size:11px;")
        root.addWidget(hint)

        helper_title = QLabel("帮手")
        helper_title.setStyleSheet("color:#f4d06f; font-size:12px; font-weight:600;")
        root.addWidget(helper_title)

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
            "QListWidget::item:selected{background:#2b1a34;}"
        )
        root.addWidget(self.list, 2)

        btns = QHBoxLayout()
        self.spawn_btn = QPushButton("放到桌面")
        self.spawn_btn.clicked.connect(self._spawn_selected)
        self.add_btn = QPushButton("新增")
        self.add_btn.clicked.connect(self._add_member)
        self.edit_btn = QPushButton("编辑")
        self.edit_btn.clicked.connect(self._edit_member)
        self.del_btn = QPushButton("删除")
        self.del_btn.clicked.connect(self._remove_member)
        btns.addWidget(self.spawn_btn)
        btns.addWidget(self.add_btn)
        btns.addWidget(self.edit_btn)
        btns.addWidget(self.del_btn)
        root.addLayout(btns)

        task_title = QLabel("委托卡")
        task_title.setStyleSheet("color:#f4d06f; font-size:12px; font-weight:600; margin-top:6px;")
        root.addWidget(task_title)
        self.task_summary = QLabel("")
        self.task_summary.setStyleSheet("color:#b6bdc8; font-size:11px;")
        root.addWidget(self.task_summary)

        self.task_list = QListWidget()
        self.task_list.currentItemChanged.connect(lambda _cur, _prev: self._update_actions())
        self.task_list.itemDoubleClicked.connect(lambda _i: self._focus_selected_task())
        self.task_list.setStyleSheet(
            "QListWidget{background:#181820; color:#e8e8ef; border:1px solid #30303a;"
            "border-radius:8px; outline:none;}"
            "QListWidget::item{border-bottom:1px solid #24242d;}"
            "QListWidget::item:selected{background:#2b1a34;}"
        )
        root.addWidget(self.task_list, 1)

        task_btns = QHBoxLayout()
        self.task_btn = QPushButton("新建委托卡")
        self.task_btn.setStyleSheet(
            "QPushButton{background:#b84d8a; color:#ffffff; border:1px solid #d06fa9;"
            "border-radius:7px; padding:5px 10px; font-size:12px; font-weight:600;}"
            "QPushButton:hover{background:#ca5d9c; border-color:#f2a7d1;}"
            "QPushButton:disabled{background:#23232c; color:#626276; border-color:#34343f;}"
        )
        self.task_btn.clicked.connect(self._create_task_card)
        self.focus_task_btn = QPushButton("显示")
        self.focus_task_btn.clicked.connect(self._focus_selected_task)
        self.hide_task_btn = QPushButton("收起")
        self.hide_task_btn.clicked.connect(self._hide_selected_task)
        self.show_all_tasks_btn = QPushButton("显示全部")
        self.show_all_tasks_btn.clicked.connect(self._show_all_tasks)
        self.hide_all_tasks_btn = QPushButton("收起全部")
        self.hide_all_tasks_btn.clicked.connect(self._hide_all_tasks)
        task_btns.addWidget(self.task_btn)
        task_btns.addWidget(self.focus_task_btn)
        task_btns.addWidget(self.hide_task_btn)
        task_btns.addWidget(self.show_all_tasks_btn)
        task_btns.addWidget(self.hide_all_tasks_btn)
        root.addLayout(task_btns)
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
        self.summary.setText(f"桌面上 {active_count} / 共 {len(self._members)} 个帮手")
        self._reload_tasks()
        self._update_actions()

    def _reload_tasks(self) -> None:
        if not hasattr(self, "task_list"):
            return
        selected_id = None
        if self.task_list.currentItem() is not None:
            selected_id = self.task_list.currentItem().data(Qt.ItemDataRole.UserRole)
        self.task_list.clear()
        tasks = self._manager.task_overview() if self._manager is not None else []
        desktop_count = sum(1 for task in tasks if task.get("onDesktop"))
        selected_row = 0
        for task in tasks:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, task["id"])
            item.setSizeHint(QSize(0, 64))
            self.task_list.addItem(item)
            self.task_list.setItemWidget(item, self._make_task_row(task))
            if selected_id == task["id"]:
                selected_row = self.task_list.count() - 1
        if self.task_list.count():
            self.task_list.setCurrentRow(selected_row)
        self.task_summary.setText(f"桌面上 {desktop_count} / 共 {len(tasks)} 张委托卡")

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
        status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        status.setFixedHeight(26)
        status.setStyleSheet(
            "background:#243329; color:#7fe0a8; border:1px solid #355c42;"
            "border-radius:8px; padding:3px 8px; font-size:11px;"
            if on_desktop
            else "background:#252936; color:#aeb5c8; border:1px solid #44495a;"
            "border-radius:8px; padding:3px 8px; font-size:11px;"
        )
        layout.addWidget(status, 0, Qt.AlignmentFlag.AlignVCenter)

        spawn = QPushButton("放到桌面" if not on_desktop else "已放置")
        spawn.setFixedHeight(28)
        spawn.setEnabled(not on_desktop and self._manager is not None)
        spawn.setStyleSheet(
            "QPushButton{background:#17131f; color:#ffc5e4; border:1px solid #3b304a;"
            "border-radius:8px; padding:5px 10px; font-size:11.5px;}"
            "QPushButton:hover{background:#211b2a; border-color:#d06fa9;}"
            "QPushButton:disabled{background:#222831; color:#6f637b; border-color:#30303a;}"
        )
        spawn.clicked.connect(lambda _checked=False, member_id=member["id"]: self._spawn_member_id(member_id))
        layout.addWidget(spawn, 0, Qt.AlignmentFlag.AlignVCenter)
        return row

    def _make_task_row(self, task: dict) -> QWidget:
        row = QWidget()
        row.setStyleSheet("background:transparent;")
        layout = QHBoxLayout(row)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(8)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(3)
        title_text = task.get("title") or "未命名委托"
        desc_text = task.get("desc") or task.get("result") or "空白委托卡"
        title = QLabel(self._compact(title_text, 22))
        title.setToolTip(title_text)
        title.setStyleSheet("color:#f0f2f7; font-size:12.5px; font-weight:600;")
        desc = QLabel(self._compact(desc_text, 34))
        desc.setToolTip(desc_text)
        desc.setStyleSheet("color:#8e94a6; font-size:11px;")
        text_col.addWidget(title)
        text_col.addWidget(desc)
        layout.addLayout(text_col, 1)

        linked = int(task.get("linkedCount") or 0)
        linked_label = QLabel(f"{linked} 帮手" if linked else "未挂载")
        linked_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        linked_label.setFixedHeight(24)
        linked_label.setStyleSheet(
            "background:#211b2a; color:#f4d06f; border:1px solid #6b5662;"
            "border-radius:8px; padding:2px 7px; font-size:10.5px;"
            if linked
            else "background:#252936; color:#aeb5c8; border:1px solid #44495a;"
            "border-radius:8px; padding:2px 7px; font-size:10.5px;"
        )
        layout.addWidget(linked_label, 0, Qt.AlignmentFlag.AlignVCenter)

        status = QLabel(self._task_state_label(task))
        status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        status.setFixedHeight(24)
        status.setStyleSheet(self._task_state_style(task))
        layout.addWidget(status, 0, Qt.AlignmentFlag.AlignVCenter)
        return row

    def _task_state_label(self, task: dict) -> str:
        if task.get("running"):
            return "处理中"
        if not task.get("onDesktop"):
            return "已收起"
        status = task.get("status") or "pending"
        return {
            "pending": "桌面",
            "done": "已完成",
            "error": "出错",
        }.get(status, status)

    def _task_state_style(self, task: dict) -> str:
        if task.get("running"):
            return (
                "background:#2b1a34; color:#ffc5e4; border:1px solid #d06fa9;"
                "border-radius:8px; padding:2px 7px; font-size:10.5px;"
            )
        if not task.get("onDesktop"):
            return (
                "background:#23232c; color:#8e94a6; border:1px solid #34343f;"
                "border-radius:8px; padding:2px 7px; font-size:10.5px;"
            )
        if task.get("status") == "done":
            return (
                "background:#243329; color:#7fe0a8; border:1px solid #355c42;"
                "border-radius:8px; padding:2px 7px; font-size:10.5px;"
            )
        if task.get("status") == "error":
            return (
                "background:#3a2428; color:#ff8b8b; border:1px solid #5a3338;"
                "border-radius:8px; padding:2px 7px; font-size:10.5px;"
            )
        return (
            "background:#252936; color:#aeb5c8; border:1px solid #44495a;"
            "border-radius:8px; padding:2px 7px; font-size:10.5px;"
        )

    def _compact(self, text: str, limit: int) -> str:
        value = " ".join((text or "").split())
        if len(value) <= limit:
            return value
        return value[: max(0, limit - 3)] + "..."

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
        if hasattr(self, "task_btn"):
            has_task = self._selected_task_id() is not None
            self.task_btn.setEnabled(self._manager is not None)
            self.focus_task_btn.setEnabled(has_task and self._manager is not None)
            self.hide_task_btn.setEnabled(has_task and self._manager is not None)
            self.show_all_tasks_btn.setEnabled(self._manager is not None)
            self.hide_all_tasks_btn.setEnabled(self._manager is not None)

    def _selected(self) -> dict | None:
        item = self.list.currentItem()
        if not item:
            return None
        mid = item.data(Qt.ItemDataRole.UserRole)
        return next((m for m in self._members if m["id"] == mid), None)

    def _selected_task_id(self) -> str | None:
        if not hasattr(self, "task_list"):
            return None
        item = self.task_list.currentItem()
        if item is None:
            return None
        value = item.data(Qt.ItemDataRole.UserRole)
        return value if isinstance(value, str) else None

    def _spawn_selected(self) -> None:
        m = self._selected()
        if not m:
            QMessageBox.information(self, "选择帮手", "先在列表里选一个帮手。")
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
        """在桌面新建一张空委托卡，用户直接在卡上写委托。"""
        if self._manager is None:
            return
        self._manager.create_task_card()
        self._reload_tasks()

    def _focus_selected_task(self) -> None:
        if self._manager is None:
            return
        task_id = self._selected_task_id()
        if task_id and self._manager.show_task_card(task_id):
            self._reload_tasks()

    def _hide_selected_task(self) -> None:
        if self._manager is None:
            return
        task_id = self._selected_task_id()
        if task_id and self._manager.hide_task_card(task_id):
            self._reload_tasks()

    def _show_all_tasks(self) -> None:
        if self._manager is None:
            return
        self._manager.show_all_task_cards()
        self._reload_tasks()

    def _hide_all_tasks(self) -> None:
        if self._manager is None:
            return
        self._manager.hide_all_task_cards()
        self._reload_tasks()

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
            self, "删除帮手", f"删除帮手「{m['name']}」？"
        ) != QMessageBox.StandardButton.Yes:
            return
        members_store.remove_member(m["id"])
        self._reload()
