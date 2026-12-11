"""Compact light-card inline popovers for the PySide6 desktop pet.

Keeps popovers small and restrained:
- `ModelPickerPopover`: single-level model switcher (checkmark + provider pill).
- `ChatMorePopover`: flat `•••` card with inline models + clean action rows.
- `PetContextPopover`: compact right-click card (~228px wide) with 3 top quick
  tiles, single-open inline accordion drawers (Actions / Outfits / Preferences)
  so it never covers the character, and a tight 2-column footer.
"""
from __future__ import annotations

from typing import Callable, Iterable, Optional

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from personai.desktop.menu_style import current_palette


class _PopoverCard(QFrame):
    """Frameless translucent popup card matching the Galgame nameplate theme."""

    _SHADOW_MARGIN = 7
    _RADIUS = 13

    def __init__(self, parent: Optional[QWidget] = None, *, width: int = 232) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._pal = current_palette()
        self._anchor_pos: Optional[QPoint] = None
        self._anchor_above = False

        outer = QVBoxLayout(self)
        m = self._SHADOW_MARGIN
        outer.setContentsMargins(m, m, m, m)
        outer.setSpacing(0)

        self._body = QWidget(self)
        self._body.setObjectName("popoverBody")
        self._body.setFixedWidth(width)
        self._body.setStyleSheet("QWidget#popoverBody{background:transparent;}")
        outer.addWidget(self._body)

        self.content = QVBoxLayout(self._body)
        self.content.setContentsMargins(8, 8, 8, 8)
        self.content.setSpacing(5)

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        m = self._SHADOW_MARGIN
        card_rect = QRect(m, m, self.width() - m * 2, self.height() - m * 2)

        dark = bool(self._pal.get("dark"))
        shadow_alpha = 48 if dark else 18
        for spread, alpha_scale in ((4, 0.35), (2, 0.7), (1, 1.0)):
            r = card_rect.adjusted(-spread, -spread + 2, spread, spread + 2)
            path = QPainterPath()
            path.addRoundedRect(r.toRectF(), self._RADIUS + spread * 0.5, self._RADIUS + spread * 0.5)
            painter.fillPath(path, QColor(15, 23, 42, int(shadow_alpha * alpha_scale)))

        path = QPainterPath()
        path.addRoundedRect(card_rect.toRectF(), self._RADIUS, self._RADIUS)
        bg = QColor(str(self._pal["bg"]))
        bg.setAlpha(248 if not dark else 244)
        painter.fillPath(path, bg)
        pen = QPen(QColor(str(self._pal["brand_line"])), 1.3)
        painter.setPen(pen)
        painter.drawPath(path)

    def _refit_on_screen(self) -> None:
        self.adjustSize()
        size = self.sizeHint()
        self.resize(size)
        if self._anchor_pos is None:
            return
        x = self._anchor_pos.x() - self._SHADOW_MARGIN
        y = (
            self._anchor_pos.y() - size.height() + self._SHADOW_MARGIN
            if self._anchor_above
            else self._anchor_pos.y() - self._SHADOW_MARGIN
        )
        screen = QApplication.screenAt(self._anchor_pos) or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            x = max(avail.left() + 4, min(x, avail.right() - size.width() - 4))
            y = max(avail.top() + 4, min(y, avail.bottom() - size.height() - 4))
        self.move(x, y)

    def popup_at(self, global_pos: QPoint, *, anchor_above: bool = False) -> None:
        self._anchor_pos = QPoint(global_pos)
        self._anchor_above = anchor_above
        self._refit_on_screen()
        self.show()
        self.raise_()

    # —— Shared compact controls ——

    def _section_label(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet(
            f"QLabel{{color:{self._pal['muted']}; font-size:10px; font-weight:600;"
            "background:transparent; padding:0 4px;}"
        )
        return lbl

    def _separator(self) -> QFrame:
        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet(f"QFrame{{background:{self._pal['sep']}; border:none;}}")
        return line

    def _text_row(
        self,
        label: str,
        on_click: Callable[[], None],
        *,
        right_text: str = "",
        danger: bool = False,
        enabled: bool = True,
        close_on_click: bool = True,
        centered: bool = False,
    ) -> QPushButton:
        pal = self._pal
        btn = QPushButton()
        btn.setEnabled(enabled)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setFixedHeight(27)
        btn.setCursor(Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor)
        hover_bg = "rgba(220, 38, 38, 0.09)" if danger else str(pal["hover"])
        text_color = "#dc2626" if (danger and not pal["dark"]) else ("#f87171" if danger else str(pal["ink"]))
        btn.setStyleSheet(
            "QPushButton{background:transparent; border:none; border-radius:7px;}"
            f"QPushButton:hover{{background:{hover_bg};}}"
            "QPushButton:disabled{opacity:0.45;}"
        )
        row = QHBoxLayout(btn)
        row.setContentsMargins(8, 0, 8, 0)
        row.setSpacing(4)
        txt = QLabel(label)
        if centered:
            txt.setAlignment(Qt.AlignmentFlag.AlignCenter)
        txt.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        txt.setStyleSheet(
            f"QLabel{{color:{text_color if enabled else pal['muted']}; font-size:11.5px; background:transparent;}}"
        )
        row.addWidget(txt, 1)
        if right_text:
            rt = QLabel(right_text)
            rt.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            rt.setStyleSheet(f"QLabel{{color:{pal['muted']}; font-size:10.5px; background:transparent;}}")
            row.addWidget(rt)

        def _handle() -> None:
            if close_on_click:
                self.close()
            on_click()

        btn.clicked.connect(_handle)
        return btn

    def _model_row(
        self,
        *,
        model_name: str,
        provider_name: str,
        selected: bool,
        on_select: Callable[[], None],
    ) -> QPushButton:
        pal = self._pal
        btn = QPushButton()
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setFixedHeight(29)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        if selected:
            btn.setStyleSheet(
                f"QPushButton{{background:{pal['brand_fill']}; border:1px solid {pal['brand_line']}; border-radius:8px;}}"
                f"QPushButton:hover{{background:{pal['brand_fill']};}}"
            )
        else:
            btn.setStyleSheet(
                "QPushButton{background:transparent; border:1px solid transparent; border-radius:8px;}"
                f"QPushButton:hover{{background:{pal['hover']};}}"
            )

        row = QHBoxLayout(btn)
        row.setContentsMargins(7, 0, 7, 0)
        row.setSpacing(5)

        check = QLabel("✓" if selected else "")
        check.setFixedWidth(12)
        check.setAlignment(Qt.AlignmentFlag.AlignCenter)
        check.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        check.setStyleSheet(
            f"QLabel{{color:{pal['brand_ink']}; font-size:11.5px; font-weight:700; background:transparent;}}"
        )
        row.addWidget(check)

        name_lbl = QLabel(model_name)
        name_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        name_lbl.setStyleSheet(
            f"QLabel{{color:{pal['brand_ink'] if selected else pal['ink']};"
            f"font-size:11.5px; font-weight:{'600' if selected else '500'}; background:transparent;}}"
        )
        name_lbl.setMinimumWidth(0)
        row.addWidget(name_lbl, 1)

        if provider_name:
            badge = QLabel(provider_name)
            badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            badge.setStyleSheet(
                f"QLabel{{color:{pal['muted']}; background:{pal['bg'] if selected else pal['bg_soft']};"
                f"border:1px solid {pal['brand_line'] if selected else pal['border']};"
                "border-radius:6px; padding:1px 5px; font-size:9.5px;}"
            )
            row.addWidget(badge)

        def _handle() -> None:
            self.close()
            on_select()

        btn.clicked.connect(_handle)
        return btn

    def _chip_button(
        self,
        label: str,
        *,
        active: bool = False,
        checkable: bool = False,
        on_click: Callable[[bool], None],
    ) -> QPushButton:
        pal = self._pal
        btn = QPushButton(label)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setCheckable(checkable)
        if checkable:
            btn.setChecked(active)
        btn.setFixedHeight(24)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)

        def _style(is_on: bool) -> str:
            if is_on:
                return (
                    f"QPushButton{{background:{pal['brand_fill']}; color:{pal['brand_ink']};"
                    f"border:1px solid {pal['brand_line']}; border-radius:12px;"
                    "padding:0 7px; font-size:10.5px; font-weight:600;}"
                    f"QPushButton:hover{{border-color:{pal['brand']};}}"
                )
            return (
                f"QPushButton{{background:{pal['bg_soft']}; color:{pal['ink']};"
                f"border:1px solid {pal['border']}; border-radius:12px;"
                "padding:0 7px; font-size:10.5px;}"
                f"QPushButton:hover{{background:{pal['hover']}; border-color:{pal['brand_line']};}}"
            )

        btn.setStyleSheet(_style(active))

        def _clicked(checked: bool = False) -> None:
            if checkable:
                btn.setStyleSheet(_style(checked))
                on_click(checked)
            else:
                on_click(True)

        btn.clicked.connect(_clicked)
        return btn


def _add_model_section(
    card: _PopoverCard,
    *,
    choices: list[dict],
    selected_id: str,
    on_select: Callable[[str], None],
    empty_text: str = "暂无可用聊天模型",
) -> None:
    if not choices:
        empty = QLabel(empty_text)
        empty.setStyleSheet(f"QLabel{{color:{card._pal['muted']}; font-size:11px; padding:3px 7px;}}")
        card.content.addWidget(empty)
        return

    container = QWidget()
    container.setStyleSheet("background:transparent;")
    v = QVBoxLayout(container)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(2)
    for item in choices:
        pid = str(item.get("id") or "")
        prov = str(item.get("name") or pid).strip()
        model = str(item.get("model") or pid).strip()
        v.addWidget(
            card._model_row(
                model_name=model,
                provider_name=prov if prov != model else "",
                selected=(pid == selected_id),
                on_select=lambda p=pid: on_select(p),
            )
        )

    if len(choices) > 5:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setFixedHeight(156)
        scroll.setStyleSheet("QScrollArea{background:transparent; border:none;}")
        scroll.setWidget(container)
        card.content.addWidget(scroll)
    else:
        card.content.addWidget(container)


class ModelPickerPopover(_PopoverCard):
    """Single-level model picker card opened by clicking the Galgame nameplate."""

    def __init__(
        self,
        parent: Optional[QWidget],
        *,
        choices: list[dict],
        selected_id: str,
        on_select: Callable[[str], None],
        on_open_settings: Callable[[], None],
        error_text: str = "",
    ) -> None:
        super().__init__(parent, width=258)
        self.content.addWidget(self._section_label("切换模型"))
        if error_text:
            err = QLabel(error_text)
            err.setStyleSheet(f"QLabel{{color:{self._pal['muted']}; font-size:11px; padding:3px 7px;}}")
            self.content.addWidget(err)
        else:
            _add_model_section(self, choices=choices, selected_id=selected_id, on_select=on_select)
        self.content.addWidget(self._separator())
        self.content.addWidget(self._text_row("模型设置…", on_open_settings))


class ChatMorePopover(_PopoverCard):
    """Flat `•••` popover card combining inline model switching and chat actions."""

    def __init__(
        self,
        parent: Optional[QWidget],
        *,
        choices: list[dict],
        selected_id: str,
        on_select_model: Callable[[str], None],
        on_open_history: Callable[[], None],
        on_clear_chat: Callable[[], None],
        can_clear: bool,
        on_open_settings: Callable[[], None],
        error_text: str = "",
    ) -> None:
        super().__init__(parent, width=258)
        self.content.addWidget(self._section_label("切换模型"))
        if error_text:
            err = QLabel(error_text)
            err.setStyleSheet(f"QLabel{{color:{self._pal['muted']}; font-size:11px; padding:3px 7px;}}")
            self.content.addWidget(err)
        else:
            _add_model_section(self, choices=choices, selected_id=selected_id, on_select=on_select_model)

        self.content.addWidget(self._separator())
        self.content.addWidget(self._text_row("闲聊历史记录…", on_open_history))
        self.content.addWidget(
            self._text_row("清空当前对话", on_clear_chat, danger=True, enabled=can_clear)
        )
        self.content.addWidget(self._separator())
        self.content.addWidget(self._text_row("设置…", on_open_settings))


class PetContextPopover(_PopoverCard):
    """Compact right-click card with single-open accordion drawers (no tall wall)."""

    def __init__(
        self,
        parent: Optional[QWidget],
        *,
        assistant_name: str,
        chat_visible: bool,
        passthrough: bool,
        voice_enabled: bool,
        half_body_dock: bool,
        current_scale: float,
        actions: Iterable[tuple[str, Callable[[], None]]],
        toggles: list[str],
        active_toggles: set[str],
        on_toggle_outfit: Callable[[str, bool], None],
        on_reset_outfits: Optional[Callable[[], None]],
        on_toggle_chat: Callable[[], None],
        on_open_workbench: Callable[[], None],
        on_toggle_passthrough: Callable[[bool], None],
        on_toggle_voice: Callable[[bool], None],
        on_toggle_half_body: Callable[[bool], None],
        on_select_scale: Callable[[float], None],
        on_reset_position: Callable[[], None],
        on_open_server_pet: Callable[[], None],
        on_open_settings: Callable[[], None],
        on_hide_pet: Callable[[], None],
        on_quit: Callable[[], None],
    ) -> None:
        super().__init__(parent, width=228)
        pal = self._pal
        _ = assistant_name

        # 1. Compact 3-tile quick bar (clean monochrome, no noisy emojis)
        tile_row = QHBoxLayout()
        tile_row.setContentsMargins(0, 0, 0, 0)
        tile_row.setSpacing(4)

        def _quick_tile(text: str, active: bool, cb: Callable[[], None]) -> QPushButton:
            btn = QPushButton(text)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setFixedHeight(28)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            if active:
                btn.setStyleSheet(
                    f"QPushButton{{background:{pal['brand_fill']}; color:{pal['brand_ink']};"
                    f"border:1px solid {pal['brand_line']}; border-radius:9px; font-size:11px; font-weight:600;}}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton{{background:{pal['bg_soft']}; color:{pal['ink']};"
                    f"border:1px solid {pal['border']}; border-radius:9px; font-size:11px; font-weight:500;}}"
                    f"QPushButton:hover{{background:{pal['hover']}; border-color:{pal['brand_line']};}}"
                )
            btn.clicked.connect(lambda: (self.close(), cb()))
            return btn

        tile_row.addWidget(_quick_tile("收起对话" if chat_visible else "展开对话", chat_visible, on_toggle_chat), 1)
        tile_row.addWidget(_quick_tile("工作台", False, on_open_workbench), 1)
        tile_row.addWidget(
            _quick_tile("穿透中" if passthrough else "穿透", passthrough, lambda: on_toggle_passthrough(not passthrough)),
            1,
        )
        self.content.addLayout(tile_row)
        self.content.addWidget(self._separator())

        # 2. Single-open inline accordion drawers (all collapsed by default!)
        drawers: list[tuple[QLabel, QWidget]] = []

        def _add_drawer(title: str, body: QWidget, *, badge: str = "") -> None:
            body.setVisible(False)
            header = QPushButton()
            header.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            header.setFixedHeight(27)
            header.setCursor(Qt.CursorShape.PointingHandCursor)
            header.setStyleSheet(
                "QPushButton{background:transparent; border:none; border-radius:7px;}"
                f"QPushButton:hover{{background:{pal['hover']};}}"
            )
            h_row = QHBoxLayout(header)
            h_row.setContentsMargins(8, 0, 8, 0)
            h_row.setSpacing(4)
            lbl = QLabel(title)
            lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            lbl.setStyleSheet(f"QLabel{{color:{pal['ink']}; font-size:11.5px; background:transparent;}}")
            h_row.addWidget(lbl, 1)
            if badge:
                b_lbl = QLabel(badge)
                b_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                b_lbl.setStyleSheet(f"QLabel{{color:{pal['muted']}; font-size:10px; background:transparent;}}")
                h_row.addWidget(b_lbl)
            arrow = QLabel("▸")
            arrow.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            arrow.setStyleSheet(f"QLabel{{color:{pal['muted']}; font-size:10.5px; background:transparent;}}")
            h_row.addWidget(arrow)
            drawers.append((arrow, body))

            def _toggle() -> None:
                will_open = not body.isVisible()
                for other_arrow, other_body in drawers:
                    other_body.setVisible(False)
                    other_arrow.setText("▸")
                if will_open:
                    body.setVisible(True)
                    arrow.setText("▾")
                self._refit_on_screen()

            header.clicked.connect(_toggle)
            self.content.addWidget(header)
            self.content.addWidget(body)

        # Drawer A: Actions
        action_list = list(actions)
        if action_list:
            act_box = QWidget()
            act_box.setStyleSheet("background:transparent;")
            grid = QGridLayout(act_box)
            grid.setContentsMargins(4, 2, 4, 4)
            grid.setSpacing(4)
            for idx, (label, callback) in enumerate(action_list):
                chip = self._chip_button(label, active=False, checkable=False, on_click=lambda _c, fn=callback: fn())
                grid.addWidget(chip, idx // 4, idx % 4)
            _add_drawer("互动动作", act_box)

        # Drawer B: Outfits
        if toggles:
            outfit_box = QWidget()
            outfit_box.setStyleSheet("background:transparent;")
            ov = QVBoxLayout(outfit_box)
            ov.setContentsMargins(4, 2, 4, 4)
            ov.setSpacing(4)
            outfit_grid = QGridLayout()
            outfit_grid.setContentsMargins(0, 0, 0, 0)
            outfit_grid.setSpacing(4)
            outfit_chips: list[QPushButton] = []
            for idx, expr_name in enumerate(toggles[:12]):
                chip = self._chip_button(
                    expr_name,
                    active=(expr_name in active_toggles),
                    checkable=True,
                    on_click=lambda checked, n=expr_name: on_toggle_outfit(n, checked),
                )
                outfit_chips.append(chip)
                outfit_grid.addWidget(chip, idx // 3, idx % 3)
            ov.addLayout(outfit_grid)
            if callable(on_reset_outfits):
                reset_btn = QPushButton("恢复默认装扮")
                reset_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                reset_btn.setFixedHeight(22)
                reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                reset_btn.setStyleSheet(
                    f"QPushButton{{background:transparent; border:none; color:{pal['brand_ink']}; font-size:10.5px;}}"
                    "QPushButton:hover{text-decoration:underline;}"
                )

                def _reset() -> None:
                    on_reset_outfits()
                    for cbtn in outfit_chips:
                        cbtn.setChecked(False)
                        cbtn.setStyleSheet(
                            f"QPushButton{{background:{pal['bg_soft']}; color:{pal['ink']};"
                            f"border:1px solid {pal['border']}; border-radius:12px;"
                            "padding:0 7px; font-size:10.5px;}"
                            f"QPushButton:hover{{background:{pal['hover']}; border-color:{pal['brand_line']};}}"
                        )

                reset_btn.clicked.connect(_reset)
                ov.addWidget(reset_btn)
            _add_drawer("装扮配件", outfit_box, badge=str(len(toggles)))

        # Drawer C: Display & Preferences
        pref_box = QWidget()
        pref_box.setStyleSheet("background:transparent;")
        pv = QVBoxLayout(pref_box)
        pv.setContentsMargins(4, 2, 4, 4)
        pv.setSpacing(4)

        pref_row = QHBoxLayout()
        pref_row.setContentsMargins(0, 0, 0, 0)
        pref_row.setSpacing(4)
        pref_row.addWidget(
            self._chip_button("语音", active=voice_enabled, checkable=True, on_click=on_toggle_voice), 1
        )
        pref_row.addWidget(
            self._chip_button("半身贴底", active=half_body_dock, checkable=True, on_click=on_toggle_half_body), 1
        )
        pref_row.addWidget(
            self._chip_button("回右下角", active=False, checkable=False, on_click=lambda _c: (self.close(), on_reset_position())),
            1,
        )
        pv.addLayout(pref_row)

        scale_row = QHBoxLayout()
        scale_row.setContentsMargins(0, 0, 0, 0)
        scale_row.setSpacing(4)
        scale_buttons: list[tuple[float, QPushButton]] = []

        def _scale_style(is_on: bool) -> str:
            if is_on:
                return (
                    f"QPushButton{{background:{pal['brand_fill']}; color:{pal['brand_ink']};"
                    f"border:1px solid {pal['brand_line']}; border-radius:10px; font-size:10px; font-weight:600;}}"
                )
            return (
                f"QPushButton{{background:{pal['bg_soft']}; color:{pal['muted']};"
                f"border:1px solid {pal['border']}; border-radius:10px; font-size:10px;}}"
                f"QPushButton:hover{{background:{pal['hover']}; color:{pal['ink']};}}"
            )

        def _choose_scale(target: float) -> None:
            on_select_scale(target)
            for s_val, s_btn in scale_buttons:
                s_btn.setStyleSheet(_scale_style(abs(s_val - target) < 0.04))

        for label, preset in (("75%", 0.75), ("100%", 1.00), ("125%", 1.25), ("150%", 1.50)):
            s_btn = QPushButton(label)
            s_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            s_btn.setFixedHeight(22)
            s_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            s_btn.setStyleSheet(_scale_style(abs(current_scale - preset) < 0.04))
            s_btn.clicked.connect(lambda _c=False, p=preset: _choose_scale(p))
            scale_buttons.append((preset, s_btn))
            scale_row.addWidget(s_btn, 1)
        pv.addLayout(scale_row)
        _add_drawer("显示与偏好", pref_box, badge=f"{round(current_scale * 100)}%")

        # 3. Tight 2-column footer
        self.content.addWidget(self._separator())
        row1 = QHBoxLayout()
        row1.setContentsMargins(0, 0, 0, 0)
        row1.setSpacing(4)
        row1.addWidget(self._text_row("服务器桌宠…", on_open_server_pet, centered=True), 1)
        row1.addWidget(self._text_row("设置…", on_open_settings, centered=True), 1)
        self.content.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setContentsMargins(0, 0, 0, 0)
        row2.setSpacing(4)
        row2.addWidget(self._text_row("关闭桌宠", on_hide_pet, centered=True), 1)
        row2.addWidget(self._text_row("退出", on_quit, danger=True, centered=True), 1)
        self.content.addLayout(row2)
