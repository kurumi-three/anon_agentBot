"""Official Bilibili deep companion plugin (`builtin.bilibili`)."""
from __future__ import annotations

from personai.config import load_app_config
from personai.plugins.contracts import PluginManifest

BILIBILI_PLUGIN_ID = "builtin.bilibili"
BILIBILI_MANIFEST = PluginManifest(BILIBILI_PLUGIN_ID)


def bilibili_enabled() -> bool:
    """Enabled by default unless explicitly set to False in `plugins.bilibili.enabled`."""
    try:
        section = (load_app_config().get("plugins") or {}).get("bilibili")
    except Exception:  # noqa: BLE001
        return True
    return not (isinstance(section, dict) and section.get("enabled") is False)


class BilibiliPlugin:
    def __init__(self, *, enabled=bilibili_enabled):
        self.enabled = enabled

    def start(self, context) -> None:
        from .tools import register_bilibili_tools

        context.contribute_tools(register_bilibili_tools)

    def stop(self, context) -> None:
        pass  # PluginHost withdraws contributed tools automatically.

    def self_check(self) -> list[dict]:
        from personai.learning.bilibili_actions import credential_warnings

        return credential_warnings()
