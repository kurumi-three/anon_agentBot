"""PersonAI package bootstrap.

Only process environment is prepared here; no Qt object is created at import
time. This keeps tests and helper entry points consistent with the main app.
"""

from personai.desktop.qt_runtime import configure_qt_environment as _configure_qt_environment

_configure_qt_environment()

del _configure_qt_environment
