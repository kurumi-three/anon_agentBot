"""项目工作区管理页（设置中心子页）。

列出已添加的项目，添加（选目录）/ 删除 / 设为当前。切换「当前活跃项目」后发出
`active_changed` 信号——由托盘接住去重启 code_watcher，让桌宠改去监听新项目。

底座对所有项目一视同仁，这里不出现任何具体领域名词。
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QListWidgetItem,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    FluentIcon as FIF,
    InfoBar,
    InfoBarPosition,
    ListWidget,
    PrimaryPushButton,
    PushButton,
    SubtitleLabel,
)

from . import workspaces
from .config import get_personai_dir
from . import settings_ui as sui


class WorkspacesPage(QWidget):
    """管理项目工作区：添加 / 删除 / 切换当前活跃项目。"""

    active_changed = Signal()  # 活跃项目变更（含删除导致的转移），托盘据此重启 watcher

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._items: list[dict] = []
        self._build_ui()
        self._reload()
        self.setObjectName("workspacesPage")

    def _build_ui(self) -> None:
        c = sui.colors()
        root = QHBoxLayout(self)
        root.setContentsMargins(*sui.page_margins())
        root.setSpacing(18)

        # —— 左：项目列表 ——
        left_panel = QWidget()
        left_panel.setObjectName("workspacesListPanel")
        left_panel.setStyleSheet(sui.panel_qss("workspacesListPanel"))
        left = QVBoxLayout(left_panel)
        left.setContentsMargins(14, 14, 14, 12)
        left.setSpacing(10)
        left.addWidget(SubtitleLabel("我的项目"))

        self.list = ListWidget()
        self.list.currentItemChanged.connect(self._on_selected)
        self.list.setStyleSheet(sui.list_widget_qss())
        left.addWidget(self.list, 1)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.add_btn = PrimaryPushButton(FIF.FOLDER_ADD, "添加项目")
        self.add_btn.clicked.connect(self._add)
        self.remove_btn = PushButton(FIF.DELETE, "删除")
        self.remove_btn.clicked.connect(self._remove)
        self.reload_btn = PushButton(FIF.SYNC, "刷新")
        self.reload_btn.clicked.connect(self._reload)
        btns.addWidget(self.add_btn)
        btns.addWidget(self.remove_btn)
        btns.addWidget(self.reload_btn)
        left.addLayout(btns)
        root.addWidget(left_panel, 2)

        # —— 右：详情 ——
        right_host = QWidget()
        right_host.setObjectName("workspacesDetailPanel")
        right_host.setStyleSheet(sui.panel_qss("workspacesDetailPanel"))
        right = QVBoxLayout(right_host)
        right.setContentsMargins(16, 14, 16, 14)
        right.setSpacing(10)

        right.addWidget(SubtitleLabel("项目详情"))

        self.name_label = BodyLabel("—")
        self.name_label.setStyleSheet(
            f"font-size:15px; font-weight:600; color:{c['text']};"
        )
        self.name_label.setWordWrap(True)
        right.addWidget(self.name_label)

        self.path_label = BodyLabel("选择左侧的项目查看详情。")
        self.path_label.setWordWrap(True)
        self.path_label.setStyleSheet(f"color:{c['text_secondary']};")
        self.path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        right.addWidget(self.path_label)

        self.state_label = CaptionLabel("")
        self.state_label.setMinimumWidth(108)
        self.state_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        right.addWidget(self.state_label)

        self.activate_btn = PrimaryPushButton("设为当前项目")
        self.activate_btn.setEnabled(False)
        self.activate_btn.clicked.connect(self._set_active)
        right.addWidget(self.activate_btn)

        open_btns = QHBoxLayout()
        self.open_dir_btn = PushButton("打开项目目录")
        self.open_dir_btn.setEnabled(False)
        self.open_dir_btn.clicked.connect(self._open_dir)
        self.open_data_dir_btn = PushButton("打开数据目录")
        self.open_data_dir_btn.clicked.connect(self._open_data_dir)
        open_btns.addWidget(self.open_dir_btn)
        open_btns.addWidget(self.open_data_dir_btn)
        right.addLayout(open_btns)

        right.addStretch(1)

        hint = CaptionLabel(
            "「当前项目」是桌宠正在协同的那个——code 监听、工作上下文都跟着它走。"
            "没添加任何项目时，默认监听本程序所在目录。"
        )
        hint.setWordWrap(True)
        right.addWidget(hint)

        root.addWidget(right_host, 2)

    # —— 数据 ——

    def _reload(self) -> None:
        prev_id = self._current_id()
        try:
            self._items = workspaces.list_workspaces()
        except Exception as e:  # noqa: BLE001
            self._error_dialog("读取失败", f"无法读取项目列表：{e}")
            self._items = []

        self.list.blockSignals(True)
        self.list.clear()
        restore_row = -1
        for idx, w in enumerate(self._items):
            mark = "● 当前　" if w["is_active"] else "○ 　　"
            exists = Path(w["path"]).is_dir()
            warn = "" if exists else "（路径不存在）"
            item = QListWidgetItem(f"{mark}{w['name']}\n{w['path']} {warn}")
            item.setData(Qt.ItemDataRole.UserRole, w["id"])
            self.list.addItem(item)
            if w["id"] == prev_id:
                restore_row = idx
        self.list.blockSignals(False)

        if not self._items:
            self._clear_detail()
            return

        self.list.setCurrentRow(restore_row if restore_row >= 0 else 0)

    def _current_id(self) -> str | None:
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _find(self, wid: str | None):
        return next((w for w in self._items if w["id"] == wid), None)

    def _on_selected(self, current: QListWidgetItem | None, _previous) -> None:
        w = self._find(current.data(Qt.ItemDataRole.UserRole) if current else None)
        if w is None:
            self._clear_detail()
            return
        self.name_label.setText(w["name"])
        self.path_label.setText(w["path"])
        exists = Path(w["path"]).is_dir()
        if not exists:
            self._set_state_badge("路径不存在", "danger")
        elif w["is_active"]:
            self._set_state_badge("当前项目", "good")
        else:
            self._set_state_badge("未激活", "muted")
        self.activate_btn.setEnabled(not w["is_active"] and exists)
        self.open_dir_btn.setEnabled(exists)

    def _clear_detail(self) -> None:
        self.name_label.setText("—")
        self.path_label.setText("选择左侧的项目查看详情。")
        self._set_state_badge("未选择", "muted")
        self.activate_btn.setEnabled(False)
        self.open_dir_btn.setEnabled(False)

    def _set_state_badge(self, text: str, tone: str) -> None:
        self.state_label.setText(text)
        self.state_label.setStyleSheet(sui.pill_style(tone))

    def _confirm_dialog(self, title: str, message: str) -> bool:
        """手动构造 QMessageBox，避免深色主题下文字不可见。"""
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

    def _error_dialog(self, title: str, message: str) -> None:
        """手动构造 QMessageBox.critical 替代，避免深色主题下文字不可见。"""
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

    # —— 操作 ——

    def _add(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "选择项目目录")
        if not directory:
            return
        try:
            entry = workspaces.add_workspace(directory)
        except ValueError as e:
            self._error_dialog("无法添加", str(e))
            return
        was_first = len(self._items) == 0
        self._reload()
        self._select_id(entry["id"])
        InfoBar.success(
            "已添加", entry["name"], parent=self, position=InfoBarPosition.TOP
        )
        # 首个项目会被自动设为活跃 → 需要重启 watcher 去监听它。
        if was_first:
            self.active_changed.emit()

    def _remove(self) -> None:
        wid = self._current_id()
        w = self._find(wid)
        if not w:
            return
        if not self._confirm_dialog(
            "删除项目",
            f"从列表移除「{w['name']}」？\n（只移除记录，不会删除磁盘上的项目文件。）",
        ):
            return
        was_active = w["is_active"]
        try:
            workspaces.remove_workspace(wid)
        except Exception as e:  # noqa: BLE001
            self._error_dialog("删除失败", str(e))
            return
        self._reload()
        InfoBar.success("已删除", "", parent=self, position=InfoBarPosition.TOP)
        # 删的是活跃项目 → 活跃项目已转移，watcher 需重启。
        if was_active:
            self.active_changed.emit()

    def _set_active(self) -> None:
        wid = self._current_id()
        if not wid:
            return
        if workspaces.set_active(wid):
            self._reload()
            self._select_id(wid)
            InfoBar.success(
                "已设为当前项目", "桌宠开始监听它。", parent=self,
                position=InfoBarPosition.TOP,
            )
            self.active_changed.emit()

    def _open_dir(self) -> None:
        w = self._find(self._current_id())
        if w and Path(w["path"]).is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(w["path"]))

    def _open_data_dir(self) -> None:
        path = get_personai_dir()
        path.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _select_id(self, wid: str) -> None:
        for i in range(self.list.count()):
            if self.list.item(i).data(Qt.ItemDataRole.UserRole) == wid:
                self.list.setCurrentRow(i)
                return
