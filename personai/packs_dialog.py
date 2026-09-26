"""知识包（Pack）管理页（设置中心子页）。

列出 `.personai/packs/` 下的所有 pack，可启用/停用（直接写回 pack.json），
并提供「打开目录」让用户自己丢新 pack 进去——这就是「加领域=加 pack」的入口。

底座对所有 pack 一视同仁，这里不出现任何具体领域名词。
"""
from __future__ import annotations

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QHBoxLayout,
    QListWidgetItem,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    FluentIcon as FIF,
    InfoBar,
    InfoBarPosition,
    ListWidget,
    PushButton,
    SubtitleLabel,
)

from . import pack_loader
from .config import get_personai_dir
from . import settings_ui as sui


class PacksPage(QWidget):
    """启用/停用本地知识包，并打开 packs 目录添加新包。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._summaries: list[pack_loader.PackSummary] = []
        self._build_ui()
        self._reload()
        self.setObjectName("packsPage")

    def _build_ui(self) -> None:
        c = sui.colors()
        root = QHBoxLayout(self)
        root.setContentsMargins(*sui.page_margins())
        root.setSpacing(18)

        left_panel = QWidget()
        left_panel.setObjectName("packsListPanel")
        left_panel.setStyleSheet(sui.panel_qss("packsListPanel"))
        left = QVBoxLayout(left_panel)
        left.setContentsMargins(14, 14, 14, 12)
        left.setSpacing(10)
        left.addWidget(SubtitleLabel("已安装的知识包"))

        self.pack_list = ListWidget()
        self.pack_list.currentItemChanged.connect(self._on_selected)
        self.pack_list.setStyleSheet(sui.list_widget_qss())
        left.addWidget(self.pack_list, 1)

        list_buttons = QHBoxLayout()
        list_buttons.setSpacing(8)
        self.open_dir_btn = PushButton(FIF.FOLDER, "打开目录")
        self.open_dir_btn.clicked.connect(self._open_packs_dir)
        self.reload_btn = PushButton(FIF.SYNC, "刷新")
        self.reload_btn.clicked.connect(self._reload)
        list_buttons.addWidget(self.open_dir_btn)
        list_buttons.addWidget(self.reload_btn)
        left.addLayout(list_buttons)
        root.addWidget(left_panel, 2)

        right_host = QWidget()
        right_host.setObjectName("packsDetailPanel")
        right_host.setStyleSheet(sui.panel_qss("packsDetailPanel"))
        right = QVBoxLayout(right_host)
        right.setContentsMargins(16, 14, 16, 14)
        right.setSpacing(10)

        right.addWidget(SubtitleLabel("知识包详情"))

        self.name_label = BodyLabel("—")
        self.name_label.setStyleSheet(
            f"font-size:15px; font-weight:600; color:{c['text']};"
        )
        self.name_label.setWordWrap(True)
        right.addWidget(self.name_label)

        self.desc_label = BodyLabel("选择左侧的知识包查看详情。")
        self.desc_label.setWordWrap(True)
        self.desc_label.setStyleSheet(f"color:{c['text_secondary']};")
        right.addWidget(self.desc_label)

        self.meta_label = CaptionLabel("")
        self.meta_label.setWordWrap(True)
        right.addWidget(self.meta_label)

        self.keywords_label = CaptionLabel("")
        self.keywords_label.setWordWrap(True)
        right.addWidget(self.keywords_label)

        self.enabled_check = CheckBox("启用此知识包")
        self.enabled_check.setEnabled(False)
        self.enabled_check.toggled.connect(self._on_toggle_enabled)
        right.addWidget(self.enabled_check)

        right.addStretch(1)

        hint = CaptionLabel(
            "在 packs 目录下新建 <pack-id>/ 文件夹（含 pack.json、knowledge/、skills/）"
            "即可添加新领域，无需改动程序。改动后点「刷新」。"
        )
        hint.setWordWrap(True)
        right.addWidget(hint)

        root.addWidget(right_host, 2)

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

    # —— 数据 ——

    def _reload(self) -> None:
        prev_id = self._current_pack_id()
        try:
            self._summaries = pack_loader.list_pack_summaries()
        except Exception as e:  # noqa: BLE001
            self._error_dialog("读取失败", f"无法读取知识包：{e}")
            self._summaries = []

        self.pack_list.blockSignals(True)
        self.pack_list.clear()
        restore_row = -1
        for idx, s in enumerate(self._summaries):
            state = "启用" if s.enabled else "停用"
            item = QListWidgetItem(
                f"{s.name}\n{s.id} · {state} · 知识 {s.knowledge_count} / 技能 {s.skill_count}"
            )
            item.setData(Qt.ItemDataRole.UserRole, s.id)
            self.pack_list.addItem(item)
            if s.id == prev_id:
                restore_row = idx
        self.pack_list.blockSignals(False)

        if not self._summaries:
            self._clear_detail()
            return

        self.pack_list.setCurrentRow(restore_row if restore_row >= 0 else 0)

    def _current_pack_id(self) -> str | None:
        item = self.pack_list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _find_summary(self, pack_id: str | None):
        return next((s for s in self._summaries if s.id == pack_id), None)

    def _on_selected(self, current: QListWidgetItem | None, _previous) -> None:
        summary = self._find_summary(
            current.data(Qt.ItemDataRole.UserRole) if current else None
        )
        if summary is None:
            self._clear_detail()
            return
        self.name_label.setText(summary.name)
        self.desc_label.setText(summary.description or "（无描述）")
        self.meta_label.setText(
            f"ID: {summary.id}    版本: {summary.version or '—'}    目录: {summary.directory}\n"
            f"知识 {summary.knowledge_count} 篇 · 技能 {summary.skill_count} 篇"
        )
        kws = "、".join(summary.keywords) if summary.keywords else "—"
        self.keywords_label.setText(f"匹配关键词：{kws}")
        self.enabled_check.blockSignals(True)
        self.enabled_check.setEnabled(True)
        self.enabled_check.setChecked(summary.enabled)
        self.enabled_check.blockSignals(False)

    def _clear_detail(self) -> None:
        self.name_label.setText("—")
        self.desc_label.setText("选择左侧的知识包查看详情。")
        self.meta_label.clear()
        self.keywords_label.clear()
        self.enabled_check.blockSignals(True)
        self.enabled_check.setChecked(False)
        self.enabled_check.setEnabled(False)
        self.enabled_check.blockSignals(False)

    def _on_toggle_enabled(self, checked: bool) -> None:
        pack_id = self._current_pack_id()
        if not pack_id:
            return
        try:
            updated = pack_loader.set_pack_enabled(pack_id, checked)
        except Exception as e:  # noqa: BLE001
            self._error_dialog("保存失败", str(e))
            self._reload()
            return
        # 同步内存概要 + 列表项文字，避免整窗重建丢选中。
        for i, s in enumerate(self._summaries):
            if s.id == updated.id:
                self._summaries[i] = updated
                item = self.pack_list.item(i)
                if item:
                    state = "启用" if updated.enabled else "停用"
                    item.setText(
                        f"{updated.name}\n{updated.id} · {state} · "
                        f"知识 {updated.knowledge_count} / 技能 {updated.skill_count}"
                    )
                break
        InfoBar.success(
            "已启用" if checked else "已停用", "", parent=self,
            position=InfoBarPosition.TOP,
        )

    def _open_packs_dir(self) -> None:
        packs_dir = get_personai_dir() / "packs"
        packs_dir.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(packs_dir)))
