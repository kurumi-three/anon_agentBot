"""Official study & textbook retrieval plugin (`builtin.study`).

While running, contributes ``search_study`` and ``import_study_material`` to the
default tool table. Stopping it withdraws both tools immediately.

Enabled by ``plugins.study.enabled`` in app-config. When unset, defaults to
``False`` for clean installs and auto-enables only if ``study/`` already holds
user Markdown notes (ignoring the bundled ``README.md``).
"""
from __future__ import annotations

from personai.config import load_app_config
from personai.plugins.contracts import PluginManifest

STUDY_PLUGIN_ID = "builtin.study"
STUDY_MANIFEST = PluginManifest(STUDY_PLUGIN_ID)


def study_enabled() -> bool:
    """Explicit ``plugins.study.enabled`` wins; unset auto-enables when ``study/`` has notes."""
    try:
        section = (load_app_config().get("plugins") or {}).get("study")
    except Exception:  # noqa: BLE001
        section = None
    if isinstance(section, dict) and isinstance(section.get("enabled"), bool):
        return section["enabled"]
    from personai.learning.study_index import has_study_materials

    return has_study_materials()


class StudyPlugin:
    def __init__(self, *, enabled=study_enabled):
        self.enabled = enabled

    def start(self, context) -> None:
        from .tools import register_study_tools

        context.contribute_tools(register_study_tools)

    def stop(self, context) -> None:
        pass  # PluginHost withdraws contributed tools automatically.
