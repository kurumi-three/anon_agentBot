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
    if current_platform != "win32" or target.get("QT_QPA_FONTDIR"):
        return changed

    # Native Windows Qt already resolves system fonts correctly. Pointing the
    # offscreen FreeType backend at the entire Windows Fonts directory makes
    # it try non-font entries and TTC faces with invalid indexes. Only honor
    # an explicit, validated override for controlled deployments and tests.
    configured = target.get("PERSONAI_QT_FONT_DIR")
    if configured and Path(configured).is_dir():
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
