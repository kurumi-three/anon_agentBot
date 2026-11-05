"""Qt runtime preparation shared by source and packaged launches."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import MutableMapping


def configure_qt_environment(
    env: MutableMapping[str, str] | None = None,
    *,
    platform: str | None = None,
) -> dict[str, str]:
    """Set process environment that must exist before QApplication is created."""

    target = os.environ if env is None else env
    current_platform = sys.platform if platform is None else platform
    changed: dict[str, str] = {}
    if current_platform != "win32":
        return changed

    # QtWebEngine's accelerated composition can produce torn dialog backdrops
    # and missing tiles on Windows. Keep web surfaces on the CPU compatibility
    # path; native OpenGL (including Live2D) keeps its existing renderer.
    # Both switches must be set before QApplication / the first web view.
    if target.get("PERSONAI_WEBENGINE_RENDERER", "software").strip().lower() != "auto":
        backend = target.get("QT_QUICK_BACKEND", "").strip()
        if not backend:
            target["QT_QUICK_BACKEND"] = "software"
            changed["QT_QUICK_BACKEND"] = "software"
            backend = "software"
        if backend == "software":
            flags = target.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
            if "--disable-gpu" not in flags.split():
                flags = (flags.rstrip() + " --disable-gpu").lstrip()
                target["QTWEBENGINE_CHROMIUM_FLAGS"] = flags
                changed["QTWEBENGINE_CHROMIUM_FLAGS"] = flags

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
    """在启动时应用外观预设的主色。

    主题初始化由桌宠启动流程负责，配置页面在 Web 管理后台中完成。
    全局控件与桌宠空间使用同一份配色和明暗设置。

    失败不影响启动：外观是次要功能，不该阻断应用。
    """
    try:
        from qfluentwidgets import Theme, setTheme, setThemeColor

        from personai.desktop import theme_presets

        theme = theme_presets.load_ui_theme()
        dark = theme_presets.resolve_dark_mode(theme["mode"])
        colors = theme_presets.resolve_colors(theme["presetId"], dark)
        setTheme({"Light": Theme.LIGHT, "Dark": Theme.DARK}.get(theme["mode"], Theme.AUTO))
        setThemeColor(colors["brand"])
    except Exception:  # noqa: BLE001
        pass
