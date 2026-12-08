"""外观主题预设：颜色方案的唯一事实源。

Qt 设置中心与 React 桌宠空间共用这一份预设表。两个渲染栈（Qt QSS / CSS 变量）
各自派生色阶，但预设的**取值**只有这一处，避免两边出现两份拷贝而分叉。

参考 KroMiose/nekro-agent 的做法：每套主题只由两个颜色决定——
brand（主色，导航栏/主按钮/选中态）与 accent（强调色，次要高亮）。
"""
from __future__ import annotations

import os
import sys
from typing import Any

from personai.common.storage import serialized_app_config
from personai.config import get_personai_dir, load_app_config
from personai.common.settings_store import save_app_config

# ── 预设表 ──────────────────────────────────────────────────────────────
# 前 5 套沿用 nekro-agent 的预设取值（便于对照参考项目）；
# personai 保留本项目原有的蓝色主色，作为默认值，保证升级后观感不突变。
THEME_PRESETS: dict[str, dict[str, Any]] = {
    "personai": {
        "label": "原色",
        "light": {"brand": "#3b82f6", "accent": "#8a7bd8"},
        "dark": {"brand": "#60a5fa", "accent": "#a78bfa"},
    },
    "kolo": {
        "label": "绯红",
        "light": {"brand": "#EA5252", "accent": "#9C6ADE"},
        "dark": {"brand": "#E05252", "accent": "#A07BE0"},
    },
    "sakura": {
        "label": "樱粉",
        "light": {"brand": "#FF9BB3", "accent": "#7986CB"},
        "dark": {"brand": "#F06292", "accent": "#5C6BC0"},
    },
    "aqua": {
        "label": "水蓝",
        "light": {"brand": "#5D9CEC", "accent": "#EC87C0"},
        "dark": {"brand": "#4A89DC", "accent": "#D770AD"},
    },
    "matcha": {
        "label": "抹茶",
        "light": {"brand": "#66BB6A", "accent": "#FFB74D"},
        "dark": {"brand": "#4CAF50", "accent": "#FFA726"},
    },
    "lilac": {
        "label": "丁香",
        "light": {"brand": "#9575CD", "accent": "#4DB6AC"},
        "dark": {"brand": "#7E57C2", "accent": "#26A69A"},
    },
}

DEFAULT_PRESET_ID = "personai"

# 存盘字面量统一为 "Light" / "Dark" / "Auto"；
# 写错不会报错，只会静默退回默认，所以这里集中定义。
THEME_MODES = ("Light", "Dark", "Auto")
DEFAULT_MODE = "Auto"


# ── 存储 ────────────────────────────────────────────────────────────────
_ui_theme_cache: tuple[tuple[object, ...], dict[str, str]] | None = None


def _config_file_signature() -> tuple[object, ...]:
    cfg_path = get_personai_dir() / "app-config.json"
    key = os.path.normcase(os.fspath(cfg_path))
    try:
        st = cfg_path.stat()
        return (key, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    except OSError:
        return (key, None)


def load_ui_theme() -> dict[str, str]:
    """读外观设置；缺失/损坏/取值非法一律回退默认，绝不抛。

    单一键（而非 presetId 与 mode 分开存）是为了避免出现
    「预设已换、模式还是旧的」这种半更新状态。
    """
    global _ui_theme_cache
    sig = _config_file_signature()
    if _ui_theme_cache is not None and _ui_theme_cache[0] == sig:
        return dict(_ui_theme_cache[1])
    raw = load_app_config().get("uiTheme")
    if isinstance(raw, str):
        # 容错：允许只存 presetId 的简写形式
        raw = {"presetId": raw}
    if not isinstance(raw, dict):
        raw = {}
    preset_id = str(raw.get("presetId") or "").strip()
    mode = str(raw.get("mode") or "").strip()
    result = {
        "presetId": preset_id if preset_id in THEME_PRESETS else DEFAULT_PRESET_ID,
        "mode": mode if mode in THEME_MODES else DEFAULT_MODE,
    }
    _ui_theme_cache = (sig, dict(result))
    return result


@serialized_app_config
def save_ui_theme(preset_id: str, mode: str) -> None:
    """写外观设置。非法取值归一化后再落盘，不抛异常。"""
    global _ui_theme_cache
    normalized = {
        "presetId": preset_id if preset_id in THEME_PRESETS else DEFAULT_PRESET_ID,
        "mode": mode if mode in THEME_MODES else DEFAULT_MODE,
    }
    cfg = load_app_config()
    cfg["uiTheme"] = normalized
    save_app_config(cfg)
    _ui_theme_cache = None


# ── 解析与派生 ──────────────────────────────────────────────────────────
def resolve_colors(preset_id: str, dark: bool) -> dict[str, str]:
    """把预设解析成当前明暗下一组实际色值。未知 presetId 回退默认。"""
    preset = THEME_PRESETS.get(preset_id) or THEME_PRESETS[DEFAULT_PRESET_ID]
    palette = preset.get("dark" if dark else "light") or {}
    return {
        "brand": str(palette.get("brand") or THEME_PRESETS[DEFAULT_PRESET_ID]["light"]["brand"]),
        "accent": str(palette.get("accent") or THEME_PRESETS[DEFAULT_PRESET_ID]["light"]["accent"]),
    }


def preset_options() -> list[dict[str, str]]:
    """给设置页用的下拉项（id + 中文名 + 一对预览色）。"""
    options = []
    for preset_id, preset in THEME_PRESETS.items():
        light = preset.get("light") or {}
        options.append(
            {
                "id": preset_id,
                "label": str(preset.get("label") or preset_id),
                "brand": str(light.get("brand") or ""),
                "accent": str(light.get("accent") or ""),
            }
        )
    return options


def _detect_system_dark_mode() -> bool:
    """检测操作系统当前是否为深色主题，不依赖第三方 GPL 控件库。"""
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            ) as key:
                value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
                return value == 0
        except Exception:  # noqa: BLE001
            pass
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QGuiApplication

        app = QGuiApplication.instance()
        if app is not None:
            scheme = app.styleHints().colorScheme()
            if scheme == Qt.ColorScheme.Dark:
                return True
            if scheme == Qt.ColorScheme.Light:
                return False
    except Exception:  # noqa: BLE001
        pass
    return False


def resolve_dark_mode(mode: str) -> bool:
    """把 "Light"/"Dark"/"Auto" 解析成最终明暗布尔值。

    解析只在这一处做：Python 侧统一读取系统明暗偏好，
    React 侧只消费这个结果，不做第二套系统判断。
    """
    if mode == "Dark":
        return True
    if mode == "Light":
        return False
    return _detect_system_dark_mode()


def snapshot_theme() -> dict[str, Any]:
    """给 React 的快照载荷：预设 + 已解析的明暗 + 实际色值。

    下发解析后的结果而非让前端自己算，是为了让「Auto 到底算不算深色」
    只有一个判断处；React 只负责把 data-theme 挂上去。

    品牌派生色（ink/fill/line）也在这里算好后下发桌宠空间，
    避免前端重复 blend/lighten/darken 而算出不同结果。
    """
    theme = load_ui_theme()
    dark = resolve_dark_mode(theme["mode"])
    colors = resolve_colors(theme["presetId"], dark)
    brand = colors["brand"]
    accent = colors["accent"]
    # 填充/描边的混合底：浅色往纯白面板混、深色往石墨面板混
    base = "#17191f" if dark else "#ffffff"
    return {
        "presetId": theme["presetId"],
        "mode": theme["mode"],
        "dark": dark,
        "brand": brand,
        "accent": accent,
        "brandInk": lighten(brand, 0.4) if dark else darken(brand, 0.2),
        "brandFill": blend(brand, 0.16 if dark else 0.1, base=base),
        "brandLine": blend(brand, 0.42 if dark else 0.32, base=base),
        # 主按钮的填充：比 brandFill 实一些，否则按钮在浅底上没有存在感
        "brandSoft": blend(brand, 0.34 if dark else 0.26, base=base),
    }


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    text = value.strip().lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    if len(text) != 6:
        raise ValueError(f"非法颜色值: {value!r}")
    return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)


def blend(color: str, alpha: float, *, base: str = "#ffffff") -> str:
    """把 color 以 alpha 混到 base 上，返回 #rrggbb。

    用于派生选中态/药丸的填充色：直接输出不透明色（而非 rgba）是为了
    在原生 Qt QSS 里叠加时不依赖父容器底色。
    """
    try:
        fr, fg, fb = _hex_to_rgb(color)
        br, bg, bb = _hex_to_rgb(base)
    except ValueError:
        return color
    ratio = max(0.0, min(1.0, float(alpha)))
    r = round(fr * ratio + br * (1 - ratio))
    g = round(fg * ratio + bg * (1 - ratio))
    b = round(fb * ratio + bb * (1 - ratio))
    return f"#{r:02x}{g:02x}{b:02x}"


def darken(color: str, amount: float = 0.2) -> str:
    """压暗（用于浅色主题下让主色做得起文字色）。"""
    return blend(color, 1.0 - max(0.0, min(1.0, amount)), base="#000000")


def lighten(color: str, amount: float = 0.2) -> str:
    """提亮（用于深色主题下的文字色）。"""
    return blend(color, 1.0 - max(0.0, min(1.0, amount)), base="#ffffff")
