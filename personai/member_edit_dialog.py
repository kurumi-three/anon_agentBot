"""帮手编辑对话框:新增/编辑一个能力帮手。

由帮手抽屉(member_drawer)使用;每个帮手可挂不同的已配置
模型、自定义形象(图片/GIF/动作表)与主题色。
"""
from __future__ import annotations

from pathlib import Path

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
    QVBoxLayout,
)

from . import members as members_store
from .config import get_app_root
from .member_avatar import MemberAvatar
from .provider_client import load_providers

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
        # 表单内的形象草稿（保存前不落盘），默认占位。
        self._avatar = dict((member or {}).get("avatar") or {"kind": "placeholder", "path": ""})
        self._tint = (member or {}).get("tint", "") or "#8cb4ff"
        self.setWindowTitle("编辑帮手" if member else "新增帮手")
        self.setMinimumWidth(460)
        self._build_ui()
        if member:
            self._load(member)
        self._refresh_avatar_preview()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        root.addWidget(QLabel("名字"))
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("例如：通用帮手 / 资料帮手 / 执行帮手")
        self.name_input.textChanged.connect(lambda _t: self._refresh_avatar_preview())
        root.addWidget(self.name_input)

        root.addWidget(QLabel("擅长什么（这个帮手负责的能力/视角）"))
        self.persona_input = QPlainTextEdit()
        self.persona_input.setPlaceholderText(
            "例如：把委托拆成可执行步骤，输出清晰方案，并标出必要假设……"
        )
        self.persona_input.setMinimumHeight(110)
        root.addWidget(self.persona_input)

        root.addWidget(QLabel("使用的模型（留空=用默认模型）"))
        self.provider_combo = QComboBox()
        self.provider_combo.addItem("（默认模型）", "")
        for p in load_providers():
            label = f"{p.name} ({p.model})" if p.model else p.name
            self.provider_combo.addItem(label, p.id)
        root.addWidget(self.provider_combo)

        # —— 形象 ——
        root.addWidget(QLabel("形象（用户自定义；留空用染色占位头像）"))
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
        root.addLayout(avatar_row)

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
        root.addLayout(sheet_grid_row)

        self.avatar_hint = QLabel("")
        self.avatar_hint.setStyleSheet("color:#888; font-size:11px;")
        self.avatar_hint.setWordWrap(True)
        root.addWidget(self.avatar_hint)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        ok = QPushButton("保存")
        ok.clicked.connect(self._on_ok)
        btns.addWidget(cancel)
        btns.addWidget(ok)
        root.addLayout(btns)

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
            QMessageBox.warning(self, "素材不存在", f"找不到内置素材：{path}")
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

    def _load(self, member: dict) -> None:
        self.name_input.setText(member.get("name", ""))
        self.persona_input.setPlainText(member.get("persona", ""))
        idx = self.provider_combo.findData(member.get("providerId", ""))
        self.provider_combo.setCurrentIndex(max(idx, 0))

    def _on_ok(self) -> None:
        name = self.name_input.text().strip()
        if not name:
            QMessageBox.warning(self, "缺少信息", "请填写帮手名字。")
            return
        persona = self.persona_input.toPlainText().strip()
        provider_id = self.provider_combo.currentData() or ""
        try:
            if self._member:
                members_store.update_member(
                    self._member["id"], name=name, persona=persona,
                    provider_id=provider_id, tint=self._tint, avatar=self._avatar,
                )
            else:
                members_store.add_member(
                    name, persona, provider_id, tint=self._tint, avatar=self._avatar,
                )
        except ValueError as e:
            QMessageBox.warning(self, "无法保存", str(e))
            return
        self.accept()
