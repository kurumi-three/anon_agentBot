"""Qt runtime preparation shared by source and packaged launches."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import MutableMapping


def _merge_chromium_flags(existing: str, *, disable_gpu: bool, angle_d3d11: bool = False) -> str:
    """Merge Chromium flags for stable GPU/software rendering and iframe IME input on Windows."""

    tokens = existing.split()
    if disable_gpu and "--disable-gpu" not in tokens:
        tokens.append("--disable-gpu")
    if angle_d3d11 and not disable_gpu:
        if not any(tok == "--use-gl" or tok.startswith("--use-gl=") for tok in tokens):
            tokens.append("--use-gl=angle")
        if not any(tok == "--use-angle" or tok.startswith("--use-angle=") for tok in tokens):
            tokens.append("--use-angle=d3d11")
    # TaskCanvasWindow (file://) embeds SettingsOverlay (http://127.0.0.1).
    # Disabling Site Isolation keeps local iframes in the main renderer process
    # so Windows TSF/IMM32 Chinese IME composition works reliably inside modals.
    if "--disable-site-isolation-trials" not in tokens:
        tokens.append("--disable-site-isolation-trials")

    required_disabled = ["IsolateOrigins", "site-per-process"]
    merged_idx: int | None = None
    disabled_features: list[str] = []
    for idx, token in enumerate(tokens):
        if token.startswith("--disable-features="):
            merged_idx = idx if merged_idx is None else merged_idx
            for feat in token.split("=", 1)[1].split(","):
                feat = feat.strip()
                if feat and feat not in disabled_features:
                    disabled_features.append(feat)
    for feat in required_disabled:
        if feat not in disabled_features:
            disabled_features.append(feat)
    feature_flag = "--disable-features=" + ",".join(disabled_features)
    if merged_idx is not None:
        cleaned: list[str] = []
        replaced = False
        for idx, token in enumerate(tokens):
            if token.startswith("--disable-features="):
                if not replaced:
                    cleaned.append(feature_flag)
                    replaced = True
            else:
                cleaned.append(token)
        tokens = cleaned
    else:
        tokens.append(feature_flag)
    return " ".join(tokens)


def _configured_webengine_renderer() -> str:
    """Read `webEngineRenderer` from app-config.json before QApplication starts."""
    try:
        from personai.config import load_app_config
        raw = str(load_app_config().get("webEngineRenderer") or "gpu").strip().lower()
        return raw if raw in {"gpu", "auto", "software"} else "gpu"
    except Exception:  # noqa: BLE001
        return "gpu"


def configure_qt_environment(
    env: MutableMapping[str, str] | None = None,
    *,
    platform: str | None = None,
    renderer: str | None = None,
) -> dict[str, str]:
    """Set process environment that must exist before QApplication is created."""

    target = os.environ if env is None else env
    current_platform = sys.platform if platform is None else platform
    changed: dict[str, str] = {}
    if current_platform != "win32":
        return changed

    # Resolve renderer mode: explicit env > explicit arg > app-config (on real startup) > software fallback for isolated dicts.
    env_mode = target.get("PERSONAI_WEBENGINE_RENDERER", "").strip().lower()
    if env_mode:
        mode = env_mode
    elif renderer is not None:
        mode = str(renderer).strip().lower()
    elif env is None:
        mode = _configured_webengine_renderer()
    else:
        mode = "software"

    disable_gpu = False
    angle_d3d11 = False
    if mode == "gpu":
        # Direct3D 11 ANGLE keeps Chromium/QtWebEngine GPU-accelerated on Windows
        # while avoiding OpenGL context contention with native Live2D rendering.
        if not target.get("QT_QUICK_BACKEND", "").strip():
            if not target.get("QSG_RHI_BACKEND", "").strip():
                target["QSG_RHI_BACKEND"] = "d3d11"
                changed["QSG_RHI_BACKEND"] = "d3d11"
            angle_d3d11 = True
        elif target.get("QT_QUICK_BACKEND", "").strip() == "software":
            disable_gpu = True
    elif mode != "auto":
        backend = target.get("QT_QUICK_BACKEND", "").strip()
        if not backend:
            target["QT_QUICK_BACKEND"] = "software"
            changed["QT_QUICK_BACKEND"] = "software"
            backend = "software"
        disable_gpu = backend == "software"

    prior_flags = target.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
    merged_flags = _merge_chromium_flags(prior_flags, disable_gpu=disable_gpu, angle_d3d11=angle_d3d11)
    if merged_flags != prior_flags:
        target["QTWEBENGINE_CHROMIUM_FLAGS"] = merged_flags
        changed["QTWEBENGINE_CHROMIUM_FLAGS"] = merged_flags

    # Native Windows Qt already resolves system fonts correctly. Pointing the
    # offscreen FreeType backend at the entire Windows Fonts directory makes
    # it try non-font entries and TTC faces with invalid indexes. Only honor
    # an explicit, validated override for controlled deployments and tests.
    configured = target.get("PERSONAI_QT_FONT_DIR")
    if not target.get("QT_QPA_FONTDIR") and configured and Path(configured).is_dir():
        target["QT_QPA_FONTDIR"] = configured
        changed["QT_QPA_FONTDIR"] = configured
    return changed


def prepare_qt_application() -> None:
    """Apply Qt attributes that are illegal to change after QApplication."""

    configure_qt_environment()
    from PySide6.QtCore import QCoreApplication, Qt

    if QCoreApplication.instance() is None:
        QCoreApplication.setAttribute(
            Qt.ApplicationAttribute.AA_ShareOpenGLContexts,
            True,
        )


def configure_application(app) -> None:
    """Apply stable application identity and a Windows system-font fallback."""

    app.setApplicationName("PersonAI")
    app.setApplicationDisplayName("PersonAI")
    app.setOrganizationName("PersonAI")
    app.setApplicationVersion("0.3.0")
    if sys.platform == "win32":
        from PySide6.QtGui import QFont

        app.setFont(QFont("Microsoft YaHei UI", 9))
    install_theme()


def install_theme() -> None:
    """在启动与切换外观时应用原生 Qt 明暗模式和品牌主色。

    主题初始化由桌宠启动流程负责，配置页面在 Web 管理后台中完成。
    原生控件与桌宠空间使用同一份配色和明暗设置。

    失败不影响启动：外观是次要功能，不该阻断应用。
    """
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QColor, QGuiApplication, QPalette

        from personai.desktop import theme_presets

        app = QGuiApplication.instance()
        if app is None:
            return
        theme = theme_presets.load_ui_theme()
        mode = theme["mode"]
        hints = app.styleHints()
        if mode == "Dark" and hasattr(hints, "setColorScheme"):
            hints.setColorScheme(Qt.ColorScheme.Dark)
        elif mode == "Light" and hasattr(hints, "setColorScheme"):
            hints.setColorScheme(Qt.ColorScheme.Light)
        elif hasattr(hints, "unsetColorScheme"):
            hints.unsetColorScheme()
        elif hasattr(hints, "setColorScheme"):
            hints.setColorScheme(Qt.ColorScheme.Unknown)

        dark = theme_presets.resolve_dark_mode(mode)
        colors = theme_presets.resolve_colors(theme["presetId"], dark)
        brand = QColor(colors["brand"])
        if brand.isValid():
            palette = app.palette()
            palette.setColor(QPalette.ColorRole.Highlight, brand)
            palette.setColor(QPalette.ColorRole.Link, brand)
            if hasattr(QPalette.ColorRole, "Accent"):
                palette.setColor(QPalette.ColorRole.Accent, brand)
            app.setPalette(palette)
    except Exception:  # noqa: BLE001
        pass
