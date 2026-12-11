"""Modern light-card inline popovers for the PySide6 desktop pet (Scheme 1).

Replaces nested cascading QMenus with cohesive, theme-matched rounded cards:
- `ModelPickerPopover`: single-click model switcher with checkmark + provider badge.
- `ChatMorePopover`: flat `•••` card with inline models + icon action rows.
- `PetContextPopover`: right-click card with quick-action tiles, live-clickable
  action/outfit chips (stay open while trying poses/accessories), scale chips,
  and subtle footer links.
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

    _SHADOW_MARGIN = 8
    _RADIUS = 14

    def __init__(self, parent: Optional[QWidget] = None, *, width: int = 264) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._pal = current_palette()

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
        self.content.setContentsMargins(10, 10, 10, 10)
        self.content.setSpacing(7)

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        m = self._SHADOW_MARGIN
        card_rect = QRect(m, m, self.width() - m * 2, self.height() - m * 2)

        # Soft layered shadow
        dark = bool(self._pal.get("dark"))
        shadow_alpha = 52 if dark else 22
        for spread, alpha_scale in ((5, 0.35), (3, 0.65), (1, 1.0)):
            r = card_rect.adjusted(-spread, -spread + 2, spread, spread + 2)
            path = QPainterPath()
            path.addRoundedRect(r.toRectF(), self._RADIUS + spread * 0.5, self._RADIUS + spread * 0.5)
            painter.fillPath(path, QColor(15, 23, 42, int(shadow_alpha * alpha_scale)))

        # Card surface + theme border matching Galgame nameplate dialog
        path = QPainterPath()
        path.addRoundedRect(card_rect.toRectF(), self._RADIUS, self._RADIUS)
        bg = QColor(str(self._pal["bg"]))
        bg.setAlpha(246 if not dark else 242)
        painter.fillPath(path, bg)
        pen = QPen(QColor(str(self._pal["brand_line"])), 1.4)
        painter.setPen(pen)
        painter.drawPath(path)

    def popup_at(self, global_pos: QPoint, *, anchor_above: bool = False) -> None:
        self.adjustSize()
        size = self.sizeHint()
        x = global_pos.x() - self._SHADOW_MARGIN
        y = (global_pos.y() - size.height() + self._SHADOW_MARGIN) if anchor_above else (global_pos.y() - self._SHADOW_MARGIN)

        screen = QApplication.screenAt(global_pos) or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            x = max(avail.left() + 4, min(x, avail.right() - size.width() - 4))
            y = max(avail.top() + 4, min(y, avail.bottom() - size.height() - 4))
        self.move(x, y)
        self.show()
        self.raise_()

    # —— Shared micro-widgets ——

    def _section_label(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet(
            f"QLabel{{color:{self._pal['muted']}; font-size:10.5px; font-weight:600;"
            "background:transparent; padding:0 2px;}"
        )
        return lbl

    def _separator(self) -> QFrame:
        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet(f"QFrame{{background:{self._pal['sep']}; border:none;}}")
        return line

    def _action_row(
        self,
        icon: str,
        label: str,
        on_click: Callable[[], None],
        *,
        hint: str = "",
        danger: bool = False,
        enabled: bool = True,
        close_on_click: bool = True,
    ) -> QPushButton:
        pal = self._pal
        btn = QPushButton()
        btn.setEnabled(enabled)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setFixedHeight(30)
        btn.setCursor(Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor)
        hover_bg = "rgba(220, 38, 38, 0.10)" if danger else str(pal["hover"])
        text_color = "#dc2626" if (danger and not pal["dark"]) else ("#f87171" if danger else str(pal["ink"]))
        btn.setStyleSheet(
            f"QPushButton{{background:transparent; border:none; border-radius:8px; text-align:left;}}"
            f"QPushButton:hover{{background:{hover_bg};}}"
            "QPushButton:disabled{opacity:0.45;}"
        )
        row = QHBoxLayout(btn)
        row.setContentsMargins(8, 0, 8, 0)
        row.setSpacing(7)
        ic = QLabel(icon)
        ic.setFixedWidth(16)
        ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ic.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        ic.setStyleSheet(
            f"QLabel{{color:{text_color if enabled else pal['muted']}; font-size:12px; background:transparent;}}"
        )
        txt = QLabel(label)
        txt.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        txt.setStyleSheet(
            f"QLabel{{color:{text_color if enabled else pal['muted']}; font-size:12px; background:transparent;}}"
        )
        row.addWidget(ic)
        row.addWidget(txt, 1)
        if hint:
            ht = QLabel(hint)
            ht.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            ht.setStyleSheet(f"QLabel{{color:{pal['muted']}; font-size:10px; background:transparent;}}")
            row.addWidget(ht)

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
        btn.setFixedHeight(32)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        if selected:
            btn.setStyleSheet(
                f"QPushButton{{background:{pal['brand_fill']}; border:1px solid {pal['brand_line']};"
                "border-radius:9px;}}"
                f"QPushButton:hover{{background:{pal['brand_fill']};}}"
            )
        else:
            btn.setStyleSheet(
                "QPushButton{background:transparent; border:1px solid transparent; border-radius:9px;}"
                f"QPushButton:hover{{background:{pal['hover']};}}"
            )

        row = QHBoxLayout(btn)
        row.setContentsMargins(8, 0, 8, 0)
        row.setSpacing(6)

        check = QLabel("✓" if selected else "")
        check.setFixedWidth(13)
        check.setAlignment(Qt.AlignmentFlag.AlignCenter)
        check.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        check.setStyleSheet(
            f"QLabel{{color:{pal['brand_ink']}; font-size:12px; font-weight:700; background:transparent;}}"
        )
        row.addWidget(check)

        name_lbl = QLabel(model_name)
        name_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        name_lbl.setStyleSheet(
            f"QLabel{{color:{pal['brand_ink'] if selected else pal['ink']};"
            f"font-size:12px; font-weight:{'600' if selected else '500'}; background:transparent;}}"
        )
        name_lbl.setMinimumWidth(0)
        row.addWidget(name_lbl, 1)

        if provider_name:
            badge = QLabel(provider_name)
            badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            badge.setStyleSheet(
                f"QLabel{{color:{pal['muted']}; background:{pal['bg'] if selected else pal['bg_soft']};"
                f"border:1px solid {pal['brand_line'] if selected else pal['border']};"
                "border-radius:7px; padding:1px 6px; font-size:10px;}"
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
        btn.setFixedHeight(26)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)

        def _style(is_on: bool) -> str:
            if is_on:
                return (
                    f"QPushButton{{background:{pal['brand_fill']}; color:{pal['brand_ink']};"
                    f"border:1px solid {pal['brand_line']}; border-radius:13px;"
                    "padding:0 9px; font-size:11px; font-weight:600;}"
                    f"QPushButton:hover{{border-color:{pal['brand']};}}"
                )
            return (
                f"QPushButton{{background:{pal['bg_soft']}; color:{pal['ink']};"
                f"border:1px solid {pal['border']}; border-radius:13px;"
                "padding:0 9px; font-size:11px;}"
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
        empty.setStyleSheet(f"QLabel{{color:{card._pal['muted']}; font-size:11.5px; padding:4px 8px;}}")
        card.content.addWidget(empty)
        return

    container = QWidget()
    container.setStyleSheet("background:transparent;")
    v = QVBoxLayout(container)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(3)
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
        scroll.setFixedHeight(175)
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
        super().__init__(parent, width=278)
        self.content.addWidget(self._section_label("切换默认模型"))
        if error_text:
            err = QLabel(error_text)
            err.setStyleSheet(f"QLabel{{color:{self._pal['muted']}; font-size:11.5px; padding:4px 8px;}}")
            self.content.addWidget(err)
        else:
            _add_model_section(self, choices=choices, selected_id=selected_id, on_select=on_select)
        self.content.addWidget(self._separator())
        self.content.addWidget(self._action_row("⚙", "模型设置…", on_open_settings))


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
        super().__init__(parent, width=278)
        self.content.addWidget(self._section_label("当前模型"))
        if error_text:
            err = QLabel(error_text)
            err.setStyleSheet(f"QLabel{{color:{self._pal['muted']}; font-size:11.5px; padding:4px 8px;}}")
            self.content.addWidget(err)
        else:
            _add_model_section(self, choices=choices, selected_id=selected_id, on_select=on_select_model)

        self.content.addWidget(self._separator())
        self.content.addWidget(self._action_row("🕘", "闲聊历史记录…", on_open_history))
        self.content.addWidget(
            self._action_row("🗑", "清空当前对话", on_clear_chat, danger=True, enabled=can_clear)
        )
        self.content.addWidget(self._separator())
        self.content.addWidget(self._action_row("⚙", "模型与系统设置…", on_open_settings))


class PetContextPopover(_PopoverCard):
    """Right-click pet card with quick tiles, live action/outfit chips, and preferences."""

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
        super().__init__(parent, width=278)
        pal = self._pal

        # Top quick-action tile bar (3 cohesive tiles)
        tile_row = QHBoxLayout()
        tile_row.setContentsMargins(0, 0, 0, 0)
        tile_row.setSpacing(6)

        def _quick_tile(icon: str, text: str, active: bool, cb: Callable[[], None], close: bool = True) -> QPushButton:
            btn = QPushButton(f"{icon} {text}")
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setFixedHeight(32)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            if active:
                btn.setStyleSheet(
                    f"QPushButton{{background:{pal['brand_fill']}; color:{pal['brand_ink']};"
                    f"border:1px solid {pal['brand_line']}; border-radius:10px; font-size:11.5px; font-weight:600;}}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton{{background:{pal['bg_soft']}; color:{pal['ink']};"
                    f"border:1px solid {pal['border']}; border-radius:10px; font-size:11.5px; font-weight:500;}}"
                    f"QPushButton:hover{{background:{pal['hover']}; border-color:{pal['brand_line']};}}"
                )

            def _run() -> None:
                if close:
                    self.close()
                cb()

            btn.clicked.connect(_run)
            return btn

        tile_row.addWidget(_quick_tile("💬", "收起对话" if chat_visible else "展开对话", chat_visible, on_toggle_chat), 1)
        tile_row.addWidget(_quick_tile("🧭", "工作台", False, on_open_workbench), 1)
        tile_row.addWidget(
            _quick_tile("👻", "穿透中" if passthrough else "穿透", passthrough, lambda: on_toggle_passthrough(not passthrough)),
            1,
        )
        self.content.addLayout(tile_row)

        # Inline live Action Chips (stay open on click so user can test poses!)
        action_list = list(actions)
        if action_list:
            self.content.addWidget(self._separator())
            self.content.addWidget(self._section_label(f"✨ 互动动作 · {assistant_name}"))
            grid = QGridLayout()
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setSpacing(5)
            cols = 4
            for idx, (label, callback) in enumerate(action_list):
                chip = self._chip_button(label, active=False, checkable=False, on_click=lambda _c, fn=callback: fn())
                grid.addWidget(chip, idx // cols, idx % cols)
            self.content.addLayout(grid)

        # Inline live Outfit Toggle Chips (stay open so user can mix & match!)
        if toggles:
            self.content.addWidget(self._separator())
            head = QHBoxLayout()
            head.setContentsMargins(0, 0, 0, 0)
            head.addWidget(self._section_label("🎀 装扮配件"))
            head.addStretch(1)
            outfit_chips: list[tuple[str, QPushButton]] = []
            if callable(on_reset_outfits):
                reset_btn = QPushButton("恢复默认")
                reset_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                reset_btn.setStyleSheet(
                    f"QPushButton{{background:transparent; border:none; color:{pal['brand_ink']};"
                    "font-size:10.5px; padding:0 2px;}"
                    "QPushButton:hover{text-decoration:underline;}"
                )

                def _reset() -> None:
                    on_reset_outfits()
                    for _name, cbtn in outfit_chips:
                        cbtn.setChecked(False)
                        cbtn.setStyleSheet(
                            f"QPushButton{{background:{pal['bg_soft']}; color:{pal['ink']};"
                            f"border:1px solid {pal['border']}; border-radius:13px;"
                            "padding:0 9px; font-size:11px;}"
                            f"QPushButton:hover{{background:{pal['hover']}; border-color:{pal['brand_line']};}}"
                        )

                reset_btn.clicked.connect(_reset)
                head.addWidget(reset_btn)
            self.content.addLayout(head)

            outfit_grid = QGridLayout()
            outfit_grid.setContentsMargins(0, 0, 0, 0)
            outfit_grid.setSpacing(5)
            cols = 3
            for idx, expr_name in enumerate(toggles[:12]):
                chip = self._chip_button(
                    expr_name,
                    active=(expr_name in active_toggles),
                    checkable=True,
                    on_click=lambda checked, n=expr_name: on_toggle_outfit(n, checked),
                )
                outfit_chips.append((expr_name, chip))
                outfit_grid.addWidget(chip, idx // cols, idx % cols)
            self.content.addLayout(outfit_grid)

        # Inline Display & Preference Chips + Scale selector
        self.content.addWidget(self._separator())
        self.content.addWidget(self._section_label("显示与偏好"))
        pref_row = QHBoxLayout()
        pref_row.setContentsMargins(0, 0, 0, 0)
        pref_row.setSpacing(5)
        pref_row.addWidget(
            self._chip_button("🔊 语音", active=voice_enabled, checkable=True, on_click=on_toggle_voice), 1
        )
        pref_row.addWidget(
            self._chip_button("📐 半身贴底", active=half_body_dock, checkable=True, on_click=on_toggle_half_body), 1
        )
        pref_row.addWidget(
            self._chip_button("↘ 回右下角", active=False, checkable=False, on_click=lambda _c: (self.close(), on_reset_position())),
            1,
        )
        self.content.addLayout(pref_row)

        scale_row = QHBoxLayout()
        scale_row.setContentsMargins(0, 0, 0, 0)
        scale_row.setSpacing(5)
        scale_buttons: list[tuple[float, QPushButton]] = []

        def _choose_scale(target: float) -> None:
            on_select_scale(target)
            for s_val, s_btn in scale_buttons:
                is_on = abs(s_val - target) < 0.04
                s_btn.setStyleSheet(
                    (
                        f"QPushButton{{background:{pal['brand_fill']}; color:{pal['brand_ink']};"
                        f"border:1px solid {pal['brand_line']}; border-radius:11px; font-size:10.5px; font-weight:600;}}"
                    )
                    if is_on
                    else (
                        f"QPushButton{{background:{pal['bg_soft']}; color:{pal['muted']};"
                        f"border:1px solid {pal['border']}; border-radius:11px; font-size:10.5px;}}"
                        f"QPushButton:hover{{background:{pal['hover']}; color:{pal['ink']};}}"
                    )
                )

        for label, preset in (("75%", 0.75), ("100%", 1.00), ("125%", 1.25), ("150%", 1.50)):
            s_btn = QPushButton(label)
            s_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            s_btn.setFixedHeight(23)
            s_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            is_cur = abs(current_scale - preset) < 0.04
            s_btn.setStyleSheet(
                (
                    f"QPushButton{{background:{pal['brand_fill']}; color:{pal['brand_ink']};"
                    f"border:1px solid {pal['brand_line']}; border-radius:11px; font-size:10.5px; font-weight:600;}}"
                )
                if is_cur
                else (
                    f"QPushButton{{background:{pal['bg_soft']}; color:{pal['muted']};"
                    f"border:1px solid {pal['border']}; border-radius:11px; font-size:10.5px;}}"
                    f"QPushButton:hover{{background:{pal['hover']}; color:{pal['ink']};}}"
                )
            )
            s_btn.clicked.connect(lambda _c=False, p=preset: _choose_scale(p))
            scale_buttons.append((preset, s_btn))
            scale_row.addWidget(s_btn, 1)
        self.content.addLayout(scale_row)

        # Clean bottom utility rows
        self.content.addWidget(self._separator())
        self.content.addWidget(self._action_row("🌐", "服务器桌宠…", on_open_server_pet))
        self.content.addWidget(self._action_row("⚙", "设置…", on_open_settings))

        foot = QHBoxLayout()
        foot.setContentsMargins(0, 0, 0, 0)
        foot.setSpacing(6)
        foot.addWidget(self._action_row("👁", "关闭桌宠", on_hide_pet), 1)
        foot.addWidget(self._action_row("⏻", "退出", on_quit, danger=True), 1)
        self.content.addLayout(foot)
