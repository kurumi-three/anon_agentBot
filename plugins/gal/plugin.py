"""Gal companion plugin (decision 0013): game-window tools as an optional plugin.

While running it contributes the four ``personai.automation`` tools to the
default tool table: the two read-only ones always, the two write ones when
``tools.uiAutomation.enabled`` is on (read on every table rebuild). Stopping
it withdraws all four; a turn still holding one is refused at execution.

Enabled by ``plugins.gal.enabled`` in app-config (default on, matching the
behaviour before 0013). The automation package is imported only here, at
start, so the core runs without it.
"""
from __future__ import annotations

from personai.config import load_app_config
from personai.plugins.contracts import PluginManifest

GAL_PLUGIN_ID = 'builtin.gal'
GAL_MANIFEST = PluginManifest(GAL_PLUGIN_ID)


def gal_enabled() -> bool:
    """Only an explicit false turns the plugin off."""
    try:
        section = (load_app_config().get('plugins') or {}).get('gal')
    except Exception:  # noqa: BLE001 - unreadable config keeps the default
        return True
    return not (isinstance(section, dict) and section.get('enabled') is False)


class GalPlugin:
    def __init__(self, *, enabled=gal_enabled):
        self.enabled = enabled

    def start(self, context) -> None:
        from .tools import (
            maybe_register_uiautomation_tools,
            register_read_only_automation_tools,
        )

        def register(registry) -> None:
            register_read_only_automation_tools(registry)
            maybe_register_uiautomation_tools(registry)
        context.contribute_tools(register)

    def stop(self, context) -> None:
        pass  # The context withdraws the tools.

    def self_check(self) -> list[dict]:
        """Optional environment problems the admin page shows as warnings.
        Each is {"code", "message"}; none of them stops the plugin."""
        warnings = []
        try:
            import win32ui  # noqa: F401
        except Exception:  # noqa: BLE001 - ImportError or a DLL load failure
            warnings.append({
                "code": "printwindow_unavailable",
                "message": "缺少 Microsoft Visual C++ 运行库（MFC），后台窗口截图不可用。"
                           "游戏窗口会被切到前台后再截图；安装 VC++ 2015-2022 运行库后重启即可恢复。",
            })
        return warnings
