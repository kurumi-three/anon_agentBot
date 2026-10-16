"""帮手工作配置对话框：新增或配置一个能力帮手。

主桌宠的人设由 roles/ 管理；这里仅配置帮手的职责、工作方式、
介入条件、模型和形象。
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QColorDialog,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from personai.workspace import members as members_store
from personai.workspace import member_profiles
from personai.config import get_app_root
from personai.desktop.member_avatar import MemberAvatar
from personai.providers.provider_client import load_providers

# 用户能选作形象的文件类型 → avatar.kind 的映射。
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
_GIF_EXTS = {".gif"}

_BUILTIN_AVATARS = [
    ("蓝色形状小助手", "kenney_shape_blue.png", "#7aa7ff"),
    ("绿色执行小助手", "kenney_shape_green.png", "#68c78f"),
    ("粉色资料小助手", "kenney_shape_pink.png", "#f08fbd"),
]


def _builtin_avatar_path(filename: str) -> Path:
    return get_app_root() / "personai" / "assets" / "companions" / filename


class MemberEditDialog(QDialog):
    """新增/编辑一个能力帮手。"""

    def __init__(self, parent=None, member: dict | None = None) -> None:
        super().__init__(parent)
        self._member = member
        self._loading_profile = False
        self._active_preset_id = ""
        # 表单内的形象草稿（保存前不落盘），默认占位。
        self._avatar = dict((member or {}).get("avatar") or {"kind": "placeholder", "path": ""})
        self._tint = (member or {}).get("tint", "") or "#8cb4ff"
        self.setWindowTitle("配置帮手" if member else "新增帮手")
        self.setMinimumWidth(520)
        self.resize(560, 640)
        self._build_ui()
        if member:
            self._load(member)
        else:
            self._apply_profile_preset("general")
        self._refresh_avatar_preview()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        tabs = QTabWidget()
        profile_tab = QWidget()
        profile_layout = QVBoxLayout(profile_tab)
        profile_layout.setContentsMargins(12, 12, 12, 12)
        profile_layout.setSpacing(8)

        note = QLabel("选择职责预设即可使用，系统会自动生成内部工作配置，无需编写提示词。")
        note.setWordWrap(True)
        note.setStyleSheet("color:#6f7783; font-size:12px;")
        profile_layout.addWidget(note)

        profile_layout.addWidget(QLabel("名字"))
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("例如：通用帮手 / 资料帮手 / 执行帮手")
        self.name_input.textChanged.connect(lambda _t: self._refresh_avatar_preview())
        profile_layout.addWidget(self.name_input)

        profile_layout.addWidget(QLabel("职责预设"))
        self.preset_combo = QComboBox()
        for preset in member_profiles.list_profile_presets():
            self.preset_combo.addItem(preset["label"], preset["id"])
        self.preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        profile_layout.addWidget(self.preset_combo)

        self.advanced_toggle = QToolButton()
        self.advanced_toggle.setText("高级设置")
        self.advanced_toggle.setCheckable(True)
        self.advanced_toggle.setChecked(False)
        self.advanced_toggle.setArrowType(Qt.ArrowType.RightArrow)
        self.advanced_toggle.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self.advanced_toggle.setAccessibleName("展开高级工作配置")
        self.advanced_toggle.toggled.connect(self._set_advanced_visible)
        profile_layout.addWidget(self.advanced_toggle)

        self.advanced_panel = QWidget()
        advanced_layout = QVBoxLayout(self.advanced_panel)
        advanced_layout.setContentsMargins(18, 0, 0, 0)
        advanced_layout.setSpacing(8)

        advanced_layout.addWidget(QLabel("职责简介"))
        self.description_input = QPlainTextEdit()
        self.description_input.setPlaceholderText("描述这个帮手的职责与适用场景。")
        self.description_input.setMinimumHeight(70)
        self.description_input.setMaximumHeight(100)
        self.description_input.textChanged.connect(self._mark_profile_custom)
        advanced_layout.addWidget(self.description_input)

        advanced_layout.addWidget(QLabel("工作方式"))
        self.instructions_input = QPlainTextEdit()
        self.instructions_input.setPlaceholderText("描述这个帮手应该如何开展工作、如何验证结果。")
        self.instructions_input.setMinimumHeight(92)
        self.instructions_input.textChanged.connect(self._mark_profile_custom)
        advanced_layout.addWidget(self.instructions_input)

        advanced_layout.addWidget(QLabel("介入条件（每行一项）"))
        self.conditions_input = QPlainTextEdit()
        self.conditions_input.setPlaceholderText("例如：发布决策前调用\n架构风险较高时调用")
        self.conditions_input.setMinimumHeight(74)
        self.conditions_input.setMaximumHeight(110)
        self.conditions_input.textChanged.connect(self._mark_profile_custom)
        advanced_layout.addWidget(self.conditions_input)
        self.advanced_panel.setVisible(False)
        profile_layout.addWidget(self.advanced_panel)
        profile_layout.addStretch(1)
        tabs.addTab(profile_tab, "工作配置")

        appearance_tab = QWidget()
        appearance_layout = QVBoxLayout(appearance_tab)
        appearance_layout.setContentsMargins(12, 12, 12, 12)
        appearance_layout.setSpacing(10)

        appearance_layout.addWidget(QLabel("使用的模型（留空=用默认模型）"))
        self.provider_combo = QComboBox()
        self.provider_combo.addItem("（默认模型）", "")
        for p in load_providers():
            label = f"{p.name} ({p.model})" if p.model else p.name
            self.provider_combo.addItem(label, p.id)
        appearance_layout.addWidget(self.provider_combo)

        # —— 形象 ——
        appearance_layout.addWidget(QLabel("形象（留空用染色占位头像）"))
        avatar_row = QHBoxLayout()
        avatar_row.setSpacing(10)
        self.avatar_preview = MemberAvatar(self._preview_member(), size=72)
        avatar_row.addWidget(self.avatar_preview)

        avatar_btns = QVBoxLayout()
        avatar_btns.setSpacing(6)
        self.pick_img_btn = QPushButton("选择图片 / 动图…")
        self.pick_img_btn.clicked.connect(self._pick_image)
        self.builtin_avatar_btn = QPushButton("内置素材")
        self.builtin_avatar_btn.clicked.connect(self._show_builtin_avatar_menu)
        self.pick_sheet_btn = QPushButton("选择动作表（spritesheet）…")
        self.pick_sheet_btn.clicked.connect(self._pick_spritesheet)
        clear_color_row = QHBoxLayout()
        self.color_btn = QPushButton("主题色")
        self.color_btn.clicked.connect(self._pick_color)
        self.clear_avatar_btn = QPushButton("清除形象")
        self.clear_avatar_btn.clicked.connect(self._clear_avatar)
        clear_color_row.addWidget(self.color_btn)
        clear_color_row.addWidget(self.clear_avatar_btn)
        avatar_btns.addWidget(self.pick_img_btn)
        avatar_btns.addWidget(self.builtin_avatar_btn)
        avatar_btns.addWidget(self.pick_sheet_btn)
        avatar_btns.addLayout(clear_color_row)
        avatar_row.addLayout(avatar_btns, 1)
        appearance_layout.addLayout(avatar_row)

        sheet_grid_row = QHBoxLayout()
        sheet_grid_row.setSpacing(8)
        self.sheet_grid_label = QLabel("动作表网格")
        self.sheet_grid_label.setStyleSheet("color:#888; font-size:11px;")
        self.sheet_cols_spin = QSpinBox()
        self.sheet_cols_spin.setRange(1, 64)
        self.sheet_cols_spin.setValue(8)
        self.sheet_cols_spin.setSuffix(" 列")
        self.sheet_cols_spin.valueChanged.connect(self._on_sheet_grid_changed)
        self.sheet_rows_spin = QSpinBox()
        self.sheet_rows_spin.setRange(1, 64)
        self.sheet_rows_spin.setValue(9)
        self.sheet_rows_spin.setSuffix(" 行")
        self.sheet_rows_spin.valueChanged.connect(self._on_sheet_grid_changed)
        sheet_grid_row.addWidget(self.sheet_grid_label)
        sheet_grid_row.addWidget(self.sheet_cols_spin)
        sheet_grid_row.addWidget(self.sheet_rows_spin)
        sheet_grid_row.addStretch(1)
        appearance_layout.addLayout(sheet_grid_row)

        self.avatar_hint = QLabel("")
        self.avatar_hint.setStyleSheet("color:#888; font-size:11px;")
        self.avatar_hint.setWordWrap(True)
        appearance_layout.addWidget(self.avatar_hint)
        appearance_layout.addStretch(1)
        tabs.addTab(appearance_tab, "模型与形象")

        root.addWidget(tabs, 1)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        ok = QPushButton("保存")
        ok.clicked.connect(self._on_ok)
        btns.addWidget(cancel)
        btns.addWidget(ok)
        root.addLayout(btns)

    def _set_advanced_visible(self, visible: bool) -> None:
        self.advanced_panel.setVisible(bool(visible))
        self.advanced_toggle.setArrowType(
            Qt.ArrowType.DownArrow if visible else Qt.ArrowType.RightArrow
        )
        self.advanced_toggle.setAccessibleName(
            "收起高级工作配置" if visible else "展开高级工作配置"
        )

    def _on_preset_changed(self, *_args) -> None:
        if self._loading_profile:
            return
        preset_id = str(self.preset_combo.currentData() or "")
        self._apply_profile_preset(preset_id)

    def _apply_profile_preset(self, preset_id: str) -> None:
        preset = member_profiles.get_profile_preset(preset_id)
        if preset is None:
            return
        previous = member_profiles.get_profile_preset(self._active_preset_id)
        current_name = self.name_input.text().strip()
        should_update_name = not current_name or (
            previous is not None
            and previous["id"] != member_profiles.CUSTOM_PRESET_ID
            and current_name == previous["name"]
        )

        self._loading_profile = True
        try:
            idx = self.preset_combo.findData(preset["id"])
            if idx >= 0 and idx != self.preset_combo.currentIndex():
                self.preset_combo.setCurrentIndex(idx)
            if preset["id"] != member_profiles.CUSTOM_PRESET_ID:
                if should_update_name and preset["name"]:
                    self.name_input.setText(preset["name"])
                self.description_input.setPlainText(preset["description"])
                self.instructions_input.setPlainText(preset["instructions"])
                self.conditions_input.setPlainText("\n".join(preset["callConditions"]))
        finally:
            self._loading_profile = False
        self._active_preset_id = str(preset["id"])

    def _mark_profile_custom(self) -> None:
        if self._loading_profile:
            return
        custom_id = member_profiles.CUSTOM_PRESET_ID
        if self.preset_combo.currentData() == custom_id:
            self._active_preset_id = custom_id
            return
        idx = self.preset_combo.findData(custom_id)
        self._loading_profile = True
        try:
            if idx >= 0:
                self.preset_combo.setCurrentIndex(idx)
        finally:
            self._loading_profile = False
        self._active_preset_id = custom_id

    def _preview_member(self) -> dict:
        return {
            "name": self.name_input.text() if hasattr(self, "name_input") else "",
            "tint": self._tint,
            "avatar": self._avatar,
        }

    def _refresh_avatar_preview(self) -> None:
        self.avatar_preview.set_member(self._preview_member())
        kind = self._avatar.get("kind", "placeholder")
        path = self._avatar.get("path", "")
        label_map = {
            "placeholder": "当前：染色占位头像",
            "image": "当前：静态图片",
            "gif": "当前：GIF 动图",
            "spritesheet": "当前：动作表（首行循环）",
        }
        tip = label_map.get(kind, "")
        if path:
            tip += f"\n{Path(path).name}"
        if hasattr(self, "sheet_cols_spin"):
            is_sheet = kind == "spritesheet"
            grid = self._avatar.get("grid") if isinstance(self._avatar.get("grid"), dict) else {}
            cols = self._sheet_dimension(grid.get("columns"), 8)
            rows = self._sheet_dimension(grid.get("rows"), 9)
            self.sheet_cols_spin.blockSignals(True)
            self.sheet_rows_spin.blockSignals(True)
            self.sheet_cols_spin.setValue(cols)
            self.sheet_rows_spin.setValue(rows)
            self.sheet_cols_spin.blockSignals(False)
            self.sheet_rows_spin.blockSignals(False)
            self.sheet_grid_label.setEnabled(is_sheet)
            self.sheet_cols_spin.setEnabled(is_sheet)
            self.sheet_rows_spin.setEnabled(is_sheet)
            if is_sheet:
                tip += f"\n网格：{cols} 列 × {rows} 行"
        self.avatar_hint.setText(tip)

    def _sheet_dimension(self, value, default: int) -> int:
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return default
        return max(1, min(64, parsed))

    def _current_sheet_grid(self) -> dict:
        return {
            "columns": self.sheet_cols_spin.value(),
            "rows": self.sheet_rows_spin.value(),
        }

    def _on_sheet_grid_changed(self, *_args) -> None:
        if self._avatar.get("kind") != "spritesheet":
            return
        self._avatar["grid"] = self._current_sheet_grid()
        self._refresh_avatar_preview()

    def _pick_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择形象图片 / 动图", "",
            "图片 (*.png *.jpg *.jpeg *.webp *.bmp *.gif)",
        )
        if not path:
            return
        ext = Path(path).suffix.lower()
        kind = "gif" if ext in _GIF_EXTS else "image"
        self._avatar = {"kind": kind, "path": path}
        self._refresh_avatar_preview()

    def _show_builtin_avatar_menu(self) -> None:
        menu = QMenu(self)
        for label, filename, tint in _BUILTIN_AVATARS:
            action = menu.addAction(label)
            action.triggered.connect(
                lambda _checked=False, file=filename, color=tint: self._use_builtin_avatar(file, color)
            )
        menu.exec(self.builtin_avatar_btn.mapToGlobal(self.builtin_avatar_btn.rect().bottomLeft()))

    def _use_builtin_avatar(self, filename: str, tint: str) -> None:
        path = _builtin_avatar_path(filename)
        if not path.exists():
            self._error_dialog("素材不存在", f"找不到内置素材：{path}")
            return
        self._avatar = {"kind": "image", "path": str(path)}
        self._tint = tint
        self._refresh_avatar_preview()

    def _pick_spritesheet(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择动作表 spritesheet", "",
            "图片 (*.png *.webp *.jpg *.jpeg)",
        )
        if not path:
            return
        # 默认按 8×9（与桌宠同款）解析；用户给同布局表即可动。
        self._avatar = {"kind": "spritesheet", "path": path, "grid": self._current_sheet_grid()}
        self._refresh_avatar_preview()

    def _pick_color(self) -> None:
        color = QColorDialog.getColor(QColor(self._tint), self, "选择主题色")
        if color.isValid():
            self._tint = color.name()
            self._refresh_avatar_preview()

    def _clear_avatar(self) -> None:
        self._avatar = {"kind": "placeholder", "path": ""}
        self._refresh_avatar_preview()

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

    def _load(self, member: dict) -> None:
        profile = member_profiles.normalized_member_profile(member)
        preset_id = profile["profilePresetId"]
        self._loading_profile = True
        try:
            self.name_input.setText(member.get("name", ""))
            idx = self.preset_combo.findData(preset_id)
            if idx < 0:
                idx = self.preset_combo.findData(member_profiles.CUSTOM_PRESET_ID)
                preset_id = member_profiles.CUSTOM_PRESET_ID
            self.preset_combo.setCurrentIndex(max(idx, 0))
            self.description_input.setPlainText(profile["description"])
            self.instructions_input.setPlainText(profile["instructions"])
            self.conditions_input.setPlainText("\n".join(profile["callConditions"]))
            provider_idx = self.provider_combo.findData(member.get("providerId", ""))
            self.provider_combo.setCurrentIndex(max(provider_idx, 0))
        finally:
            self._loading_profile = False
        self._active_preset_id = str(preset_id)

    def _on_ok(self) -> None:
        name = self.name_input.text().strip()
        if not name:
            self._error_dialog("缺少信息", "请填写帮手名字。")
            return
        description = self.description_input.toPlainText().strip()
        if not description:
            self._error_dialog("缺少信息", "请填写这个帮手的职责简介。")
            return
        instructions = self.instructions_input.toPlainText().strip()
        call_conditions = member_profiles.normalize_call_conditions(
            self.conditions_input.toPlainText()
        )
        preset_id = str(
            self.preset_combo.currentData() or member_profiles.CUSTOM_PRESET_ID
        )
        provider_id = self.provider_combo.currentData() or ""
        try:
            if self._member:
                members_store.update_member(
                    self._member["id"],
                    name=name,
                    description=description,
                    instructions=instructions,
                    call_conditions=call_conditions,
                    profile_preset_id=preset_id,
                    provider_id=provider_id,
                    tint=self._tint,
                    avatar=self._avatar,
                )
            else:
                members_store.add_member(
                    name,
                    provider_id=provider_id,
                    description=description,
                    instructions=instructions,
                    call_conditions=call_conditions,
                    profile_preset_id=preset_id,
                    tint=self._tint,
                    avatar=self._avatar,
                )
        except ValueError as e:
            self._error_dialog("无法保存", str(e))
            return
        self.accept()
