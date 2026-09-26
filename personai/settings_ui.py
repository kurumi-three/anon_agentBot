"""设置中心 UI 公共样式：主题自适应的列表行 / 底栏 / 分区卡。

各设置子页共用，避免每页硬编码浅色字色导致深色主题下发灰。

主色（accent）从 theme_presets 读取并派生：选中态、pill、强调文字都跟着走，
所以用户在「外观」页换预设时，整个设置中心一起变色，而不是只有按钮变。
"""
from __future__ import annotations

from qfluentwidgets import isDarkTheme

from . import theme_presets


def is_dark() -> bool:
    try:
        return bool(isDarkTheme())
    except Exception:  # noqa: BLE001
        return False


def _accent() -> dict[str, str]:
    """当前预设下解析出的 brand / accent 及其派生色。"""
    theme = theme_presets.load_ui_theme()
    dark = is_dark()
    base = theme_presets.resolve_colors(theme["presetId"], dark)
    brand = base["brand"]
    accent = base["accent"]
    return {
        "brand": brand,
        "accent": accent,
        # 文字用的强调色：浅色底要压暗、深色底要提亮，否则对比度不够
        "accent_ink": theme_presets.lighten(brand, 0.45) if dark else theme_presets.darken(brand, 0.18),
        # 选中/高亮填充与描边：直接给不透明色，避免依赖父容器底色
        "accent_fill": theme_presets.blend(brand, 0.24 if dark else 0.12, base="#2a2a2e" if dark else "#ffffff"),
        "accent_line": theme_presets.blend(brand, 0.55 if dark else 0.38, base="#2a2a2e" if dark else "#ffffff"),
        "accent_soft": theme_presets.blend(accent, 0.22 if dark else 0.12, base="#2a2a2e" if dark else "#ffffff"),
    }


def colors() -> dict[str, str]:
    """返回当前主题下的一组语义色。"""
    if is_dark():
        palette = {
            "text": "#e8eaed",
            "text_secondary": "#9aa0a6",
            "text_muted": "#7a8088",
            "surface": "rgba(255,255,255,0.04)",
            "surface_strong": "rgba(255,255,255,0.07)",
            "border": "rgba(255,255,255,0.10)",
            "border_strong": "rgba(255,255,255,0.16)",
            "hover": "rgba(255,255,255,0.06)",
            "chip_bg": "rgba(255,255,255,0.08)",
            "chip_fg": "#c4c7ce",
            "chip_border": "rgba(255,255,255,0.12)",
            "ok_bg": "rgba(34,197,94,0.15)",
            "ok_fg": "#86efac",
            "ok_border": "rgba(34,197,94,0.35)",
            "off_bg": "rgba(255,255,255,0.06)",
            "off_fg": "#9aa0a6",
            "off_border": "rgba(255,255,255,0.12)",
            "warn_bg": "rgba(234,179,8,0.15)",
            "warn_fg": "#fde68a",
            "warn_border": "rgba(234,179,8,0.35)",
            "danger_bg": "rgba(239,68,68,0.15)",
            "danger_fg": "#fca5a5",
            "danger_border": "rgba(239,68,68,0.35)",
            "bottom_bar": "rgba(32,32,36,0.92)",
            "panel": "rgba(255,255,255,0.03)",
        }
    else:
        palette = {
            "text": "#111827",
            "text_secondary": "#5f6673",
            "text_muted": "#8b929e",
            "surface": "rgba(0,0,0,0.02)",
            "surface_strong": "rgba(0,0,0,0.04)",
            "border": "rgba(0,0,0,0.08)",
            "border_strong": "rgba(0,0,0,0.12)",
            "hover": "rgba(0,0,0,0.04)",
            "chip_bg": "#eef2f7",
            "chip_fg": "#475569",
            "chip_border": "#d7dde7",
            "ok_bg": "#dff6dd",
            "ok_fg": "#107c10",
            "ok_border": "#9fd89f",
            "off_bg": "#f3f3f3",
            "off_fg": "#616161",
            "off_border": "#d0d0d0",
            "warn_bg": "#fff4ce",
            "warn_fg": "#8a5a00",
            "warn_border": "#f3d26a",
            "danger_bg": "#fde7e9",
            "danger_fg": "#a4262c",
            "danger_border": "#f1a7ad",
            "bottom_bar": "rgba(255,255,255,0.92)",
            "panel": "rgba(0,0,0,0.02)",
        }
    # 选中态由预设主色派生（此前是写死的蓝/青两套，和主色本就不一致）
    accent = _accent()
    palette["selected"] = accent["accent_fill"]
    palette["selected_border"] = accent["accent_line"]
    palette.update(accent)
    return palette



def list_widget_qss() -> str:
    c = colors()
    return (
        "QListWidget{background:transparent; border:none; outline:none;}"
        f"QListWidget::item{{border-radius:10px; margin:3px 0; padding:0;"
        f"border:1px solid transparent;}}"
        f"QListWidget::item:hover{{background:{c['hover']};"
        f"border:1px solid {c['border']};}}"
        f"QListWidget::item:selected{{background:{c['selected']};"
        f"border:1px solid {c['selected_border']};}}"
    )


def bottom_bar_qss(object_name: str) -> str:
    c = colors()
    return (
        f"QWidget#{object_name}{{"
        f"background:{c['bottom_bar']};"
        f"border:1px solid {c['border']};"
        f"border-radius:12px;"
        f"}}"
    )


def panel_qss(object_name: str) -> str:
    c = colors()
    return (
        f"QWidget#{object_name}{{"
        f"background:{c['panel']};"
        f"border:1px solid {c['border']};"
        f"border-radius:12px;"
        f"}}"
    )


def pill_style(tone: str = "muted") -> str:
    c = colors()
    key = {
        "good": ("ok_bg", "ok_fg", "ok_border"),
        "ok": ("ok_bg", "ok_fg", "ok_border"),
        "warning": ("warn_bg", "warn_fg", "warn_border"),
        "danger": ("danger_bg", "danger_fg", "danger_border"),
        "muted": ("off_bg", "off_fg", "off_border"),
        "off": ("off_bg", "off_fg", "off_border"),
    }.get(tone, ("off_bg", "off_fg", "off_border"))
    bg, fg, border = c[key[0]], c[key[1]], c[key[2]]
    return (
        f"background-color:{bg}; color:{fg}; border:1px solid {border};"
        "border-radius:9px; padding:2px 8px; font-size:11px; font-weight:600;"
    )


def page_margins() -> tuple[int, int, int, int]:
    return (22, 18, 22, 16)


def page_spacing() -> int:
    return 14
