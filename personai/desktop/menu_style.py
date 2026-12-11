"""Shared modern Qt menu, dialog, and dynamic tray-icon styling for the desktop pet.

Aligns Qt popups (`PetWindow` context menu, `TrayController` menu, `ChatPanel`
menus, and confirmation dialogs) with the React Workbench's light/dark neutral
surfaces and active brand preset, eliminating Win32 sharp-corner artifacts.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QMenu, QMessageBox, QWidget

from personai.config import get_companion_live2d_path
from personai.desktop import theme_presets
from personai.prompts.assistant_identity import assistant_identity


def current_palette() -> dict[str, object]:
    snap = theme_presets.snapshot_theme()
    dark = bool(snap.get("dark"))
    brand = str(snap.get("brand") or ("#60a5fa" if dark else "#3b82f6"))
    brand_ink = str(snap.get("brandInk") or brand)
    brand_fill = str(snap.get("brandFill") or ("#1f2d46" if dark else "#edf3ff"))
    brand_line = str(snap.get("brandLine") or ("#2e4772" if dark else "#bfd6fb"))
    if dark:
        return {
            "dark": True,
            "brand": brand,
            "brand_ink": brand_ink,
            "brand_fill": brand_fill,
            "brand_line": brand_line,
            "bg": "#181b22",
            "bg_soft": "#20242e",
            "hover": "#252a36",
            "border": "#2e3442",
            "sep": "#272c38",
            "ink": "#eceef4",
            "muted": "#868e9f",
        }
    return {
        "dark": False,
        "brand": brand,
        "brand_ink": brand_ink,
        "brand_fill": brand_fill,
        "brand_line": brand_line,
        "bg": "#ffffff",
        "bg_soft": "#f4f6fa",
        "hover": "#f1f4f9",
        "border": "#d8dee8",
        "sep": "#eaedf2",
        "ink": "#181b22",
        "muted": "#727a8a",
    }


def menu_qss(pal: Optional[dict[str, object]] = None, *, compact: bool = False) -> str:
    p = pal or current_palette()
    if compact:
        return (
            f"QMenu{{background:{p['bg']}; color:{p['ink']}; border:1px solid {p['brand_line']};"
            "border-radius:9px; padding:3px;"
            "font-family:'Segoe UI Variable Text','Microsoft YaHei UI','Microsoft YaHei',sans-serif;"
            "font-size:11px;}"
            "QMenu::item{background:transparent; padding:3px 10px 3px 8px; border-radius:5px; margin:0px;}"
            f"QMenu::item:selected{{background:{p['hover']}; color:{p['ink']};}}"
            f"QMenu::item:disabled{{color:{p['muted']}; background:transparent; font-size:10px; font-weight:600;}}"
            f"QMenu::separator{{height:1px; background:{p['sep']}; margin:3px 5px;}}"
            "QMenu::indicator{width:8px; height:8px; margin-left:4px; margin-right:3px;}"
            f"QMenu::indicator:non-exclusive:unchecked,QMenu::indicator:exclusive:unchecked"
            f"{{border:1px solid {p['border']}; border-radius:4px; background:{p['bg_soft']};}}"
            f"QMenu::indicator:non-exclusive:checked,QMenu::indicator:exclusive:checked"
            f"{{border:1px solid {p['brand']}; border-radius:4px; background:{p['brand']};}}"
        )
    return (
        f"QMenu{{background:{p['bg']}; color:{p['ink']}; border:1px solid {p['brand_line']};"
        "border-radius:10px; padding:4px;"
        "font-family:'Segoe UI Variable Text','Microsoft YaHei UI','Microsoft YaHei',sans-serif;"
        "font-size:11px;}"
        "QMenu::item{background:transparent; padding:4px 12px 4px 8px; border-radius:6px; margin:0px;}"
        f"QMenu::item:selected{{background:{p['hover']}; color:{p['ink']};}}"
        f"QMenu::item:disabled{{color:{p['muted']}; background:transparent; font-size:10px; font-weight:600;}}"
        f"QMenu::separator{{height:1px; background:{p['sep']}; margin:3px 6px;}}"
        "QMenu::indicator{width:9px; height:9px; margin-left:4px; margin-right:3px;}"
        f"QMenu::indicator:non-exclusive:unchecked,QMenu::indicator:exclusive:unchecked"
        f"{{border:1px solid {p['border']}; border-radius:4px; background:{p['bg_soft']};}}"
        f"QMenu::indicator:non-exclusive:checked,QMenu::indicator:exclusive:checked"
        f"{{border:1px solid {p['brand']}; border-radius:4px; background:{p['brand']};}}"
    )


def apply_menu_theme(menu: QMenu, *, compact: bool = False) -> None:
    """Configure translucent frameless flags + rounded QSS so corners never clip black.

    Note: `QMenu.setStyleSheet` resets platform popup window flags in Qt, so
    `FramelessWindowHint | NoDropShadowWindowHint` must be applied AFTER `setStyleSheet`.
    """
    menu.setStyleSheet(menu_qss(compact=compact))
    menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    menu.setWindowFlags(
        menu.windowFlags()
        | Qt.WindowType.FramelessWindowHint
        | Qt.WindowType.NoDropShadowWindowHint
    )


def create_styled_menu(parent: Optional[QWidget] = None, *, compact: bool = False) -> QMenu:
    menu = QMenu(parent)
    apply_menu_theme(menu, compact=compact)
    menu.aboutToShow.connect(lambda m=menu, c=compact: apply_menu_theme(m, compact=c))
    return menu


def assistant_display_name() -> str:
    """Resolve the active pet's display name (configured assistant name or Live2D folder name)."""
    try:
        name = str(assistant_identity().get("name") or "").strip()
    except Exception:  # noqa: BLE001
        name = ""
    if name and name not in {"桌宠", "PersonAI"}:
        return name
    try:
        model_path = get_companion_live2d_path()
        if model_path:
            folder = Path(model_path).parent.name.strip()
            if folder:
                return folder
    except Exception:  # noqa: BLE001
        pass
    return name or "PersonAI"


def make_tray_icon(*, state: str = "idle") -> QIcon:
    """Render a crisp 64x64 brand squircle icon with a live status badge."""
    pal = current_palette()
    brand = QColor(str(pal["brand"]))
    darker = brand.darker(118)

    pm = QPixmap(64, 64)
    pm.fill(QColor(0, 0, 0, 0))
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    grad = QLinearGradient(QPointF(6, 6), QPointF(56, 58))
    grad.setColorAt(0.0, brand.lighter(110))
    grad.setColorAt(1.0, darker)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(grad)
    painter.drawRoundedRect(QRectF(4, 4, 54, 54), 15, 15)

    # Minimalist companion ears + face silhouette in crisp white
    head = QPainterPath()
    head.moveTo(18, 35)
    head.lineTo(19, 19)
    head.lineTo(27, 25)
    head.quadTo(31, 23, 35, 25)
    head.lineTo(43, 19)
    head.lineTo(44, 35)
    head.quadTo(44, 45, 31, 45)
    head.quadTo(18, 45, 18, 35)
    painter.setBrush(QColor(255, 255, 255, 242))
    painter.drawPath(head)

    # Eyes
    painter.setBrush(darker)
    painter.drawEllipse(QPointF(26.5, 34.5), 2.4, 2.8)
    painter.drawEllipse(QPointF(35.5, 34.5), 2.4, 2.8)

    # Bottom-right live status dot
    dot_colors = {
        "idle": "#22c55e",
        "busy": "#38bdf8",
        "passthrough": "#94a3b8",
        "hidden": "#64748b",
    }
    dot = QColor(dot_colors.get(state, "#22c55e"))
    painter.setBrush(QColor("#111318" if pal["dark"] else "#ffffff"))
    painter.drawEllipse(QPointF(50, 50), 9.5, 9.5)
    painter.setBrush(dot)
    painter.drawEllipse(QPointF(50, 50), 6.5, 6.5)

    painter.end()
    return QIcon(pm)


def show_themed_message_box(
    title: str,
    message: str,
    *,
    confirm: bool = False,
    warning: bool = False,
) -> bool:
    pal = current_palette()
    dialog = QMessageBox()
    dialog.setWindowTitle(title)
    dialog.setIcon(
        QMessageBox.Icon.Question
        if confirm
        else QMessageBox.Icon.Warning
        if warning
        else QMessageBox.Icon.Information
    )
    dialog.setTextFormat(Qt.TextFormat.PlainText)
    dialog.setText(message)
    if confirm:
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        dialog.setDefaultButton(QMessageBox.StandardButton.No)
        yes_btn = dialog.button(QMessageBox.StandardButton.Yes)
        no_btn = dialog.button(QMessageBox.StandardButton.No)
        if yes_btn is not None:
            yes_btn.setText("确认开启")
        if no_btn is not None:
            no_btn.setText("取消")
    else:
        dialog.setStandardButtons(QMessageBox.StandardButton.Ok)
        dialog.setDefaultButton(QMessageBox.StandardButton.Ok)
        ok_btn = dialog.button(QMessageBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setText("知道了")

    dialog.setStyleSheet(
        f"QMessageBox{{background:{pal['bg']}; color:{pal['ink']};}}"
        f"QMessageBox QLabel{{color:{pal['ink']}; font-size:13px; line-height:1.5;}}"
        f"QMessageBox QPushButton{{min-width:78px; min-height:30px; border:1px solid {pal['border']};"
        f"border-radius:15px; background:{pal['bg_soft']}; color:{pal['ink']}; padding:0 16px; font-size:12.5px;}}"
        f"QMessageBox QPushButton:hover{{background:{pal['hover']}; border-color:{pal['brand']};}}"
    )
    result = dialog.exec()
    return result == QMessageBox.StandardButton.Yes if confirm else True
