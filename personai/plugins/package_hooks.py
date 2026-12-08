"""What an installed plugin package provides to the core (decision 0014).

Registered when the plugin service loads the package, whether or not the
plugin is enabled or running: settings, the routes that manage the plugin's
own data, data-format answers the core needs for old sessions, and (decision
0017) the admin pages, status cards and extra settings fields it declares. Turning
QQ off, or QQ failing to connect, must leave its settings reachable so it can
be turned back on or fixed.

Tools, channel rules and assemblers follow the running plugin instead and are
registered from ``start`` (``PluginContext``, decisions 0013 and 0014).

Pure registry: importing it loads no plugin and no other subsystem.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Optional


@dataclass(frozen=True)
class SettingsSection:
    """One admin settings page owned by a plugin package.

    The generic parts stay in ``admin.config``: field validation, revisions,
    the settings event. A section supplies what is its own.
    """

    name: str
    fields: tuple[dict, ...]
    apply_hint: str
    # () -> (form values by field key, extra response entries). Secrets blanked.
    load: Callable[[], tuple[dict, dict]]
    # (validated values) -> None. Raise ValueError for a user-facing error.
    save: Callable[[dict], None]
    # Keys an untouched form sends absent (credentials) -> the value meaning
    # "keep the saved one".
    absent_defaults: dict[str, Any] = field(default_factory=dict)
    # () -> extra state hashed into the revision (e.g. a stored credential marker).
    revision_extra: Optional[Callable[[], Any]] = None
    # (load extras, field key) -> choices for a 'tool-choices' field.
    tool_choices: Optional[Callable[[dict, str], list]] = None
    # After a successful save, outside the settings lock (e.g. restart the plugin).
    after_save: Optional[Callable[[], None]] = None


@dataclass(frozen=True)
class AdminRoutes:
    """Admin API routes for a plugin's own data, plus large-body upload limits.

    ``register(router, success, operation)`` adds the routes; ``upload_limits``
    maps an API path (under ``/api/v1``) to (byte limit, streamed).
    """

    owner: str
    register: Callable[[Any, Any, Any], None]
    upload_limits: dict[str, tuple[int, bool]] = field(default_factory=dict)


# Navigation groups of the admin page a plugin page may join (ui/src/admin/navigation.ts),
# and the panels the core frontend knows how to draw (decision 0017). A plugin
# declares; it never supplies code to the admin page.
ADMIN_GROUPS = ('general', 'models', 'plugins', 'pet', 'system')
ADMIN_PANELS = ('qq-emoji',)
# The core's own admin page ids (ui/src/admin/navigation.ts and its aliases);
# a plugin page may not take one.
CORE_PAGES = frozenset({
    'general', 'settings', 'vector-model', 'embedding', 'vector', 'decision-model', 'usage', 'decision',
    'appearance', 'soul', 'speech', 'vision', 'privacy', 'behavior',
    'workspace-instructions', 'memories', 'memory-behavior', 'recall', 'conversation-memory',
    'packs', 'skills', 'learning', 'plugins',
    'projects', 'archived-sessions', 'deliveries', 'execution', 'approval-rules', 'diagnostics', 'logs', 'data',
    'permissions', 'models', 'pet', 'memory', 'workspace', 'system', 'capabilities', 'workspaces', 'overview', 'coding',
})


@dataclass(frozen=True)
class AdminPage:
    """An admin page a plugin package declares (decision 0017). The core draws
    it: the plugin's settings section, then the named core panels."""

    id: str
    owner: str
    group: str
    label: str
    title: str
    description: str = ''
    settings: str = ''              # the plugin's settings section shown on the page
    panels: tuple[str, ...] = ()    # core panels below it, from ADMIN_PANELS
    # The plugin's own status and error codes -> text, for its status card and page.
    status_text: dict[str, str] = field(default_factory=dict)
    # () -> {"state", "error", ...}: the diagnostics card. None: no card.
    status: Optional[Callable[[], dict]] = None
    # (status) -> state, incidentKey, severity, message, immediate. No IO.
    health: Optional[Callable[[dict], dict]] = None


@dataclass(frozen=True)
class ExtraFields:
    """Settings fields a plugin adds to a core settings page (decision 0017):
    shown after the core's own while the package is loaded."""

    section: str
    owner: str
    fields: tuple[dict, ...]
    # After a successful save of that page, outside the settings lock.
    after_save: Optional[Callable[[], None]] = None


_lock = threading.Lock()
_sections: dict[str, SettingsSection] = {}
_pages: dict[str, AdminPage] = {}
_extra_fields: dict[str, ExtraFields] = {}
_routes: dict[str, AdminRoutes] = {}
# Channel -> () -> the owner's namespace for memory eligibility ("" when unset).
_owner_namespaces: dict[str, Callable[[], str]] = {}


def _add(table: dict, key: str, value: Any, what: str) -> Callable[[], None]:
    with _lock:
        if key in table:
            raise ValueError(f'{what} {key} 已登记')
        table[key] = value

    def remove() -> None:
        with _lock:
            if table.get(key) is value:
                del table[key]
    return remove


def register_section(section: SettingsSection) -> Callable[[], None]:
    return _add(_sections, section.name, section, '设置分区')


def register_routes(routes: AdminRoutes) -> Callable[[], None]:
    return _add(_routes, routes.owner, routes, '管理接口')


def register_page(page: AdminPage) -> Callable[[], None]:
    """Only an official plugin's page, in a known group, with known panels, not
    over a core page (decision 0017)."""
    from personai.plugins.official import load_catalog
    if page.owner not in load_catalog():
        raise ValueError(f'只有官方插件可以登记后台页面：{page.owner}')
    if not page.id or page.id in CORE_PAGES:
        raise ValueError(f'后台页面 {page.id or "（空）"} 与核心页面重名')
    # Older manifests can target the former memory group; the UI places them under plugins.
    if page.group not in ADMIN_GROUPS and page.group != 'memory':
        raise ValueError(f'未知的后台导航分组：{page.group}')
    unknown = [name for name in page.panels if name not in ADMIN_PANELS]
    if unknown:
        raise ValueError(f'未知的后台面板：{", ".join(unknown)}')
    return _add(_pages, page.id, page, '后台页面')


def register_fields(extra: ExtraFields) -> Callable[[], None]:
    from personai.plugins.official import load_catalog
    if extra.owner not in load_catalog():
        raise ValueError(f'只有官方插件可以向核心设置页添加字段：{extra.owner}')
    return _add(_extra_fields, f'{extra.section}:{extra.owner}', extra, '附加设置字段')


def register_owner_namespace(channel: str, resolve: Callable[[], str]) -> Callable[[], None]:
    return _add(_owner_namespaces, channel, resolve, '主人命名空间')


def register_all(*steps: Callable[[], Callable[[], None]]) -> list[Callable[[], None]]:
    """Register several hooks as one unit. Each step registers one hook and
    returns its removal. If a step fails, the hooks already registered are
    removed in reverse order and the error is raised, so a failed package
    leaves nothing behind and a later retry can register again."""
    removals: list[Callable[[], None]] = []
    try:
        for step in steps:
            removals.append(step())
    except BaseException:
        for remove in reversed(removals):
            try:
                remove()
            except Exception:  # noqa: BLE001 - keep undoing the rest, report the original error
                pass
        raise
    return removals


def section(name: str) -> Optional[SettingsSection]:
    with _lock:
        return _sections.get(name)


def sections() -> dict[str, SettingsSection]:
    with _lock:
        return dict(_sections)


def pages() -> list[AdminPage]:
    with _lock:
        return sorted(_pages.values(), key=lambda page: (page.group, page.id))


def page(page_id: str) -> Optional[AdminPage]:
    with _lock:
        return _pages.get(page_id)


def extra_fields(section: str) -> list[ExtraFields]:
    with _lock:
        return sorted((extra for extra in _extra_fields.values() if extra.section == section),
                      key=lambda extra: extra.owner)


def all_routes() -> list[AdminRoutes]:
    with _lock:
        return list(_routes.values())


def upload_limit(path: str) -> Optional[tuple[int, bool]]:
    with _lock:
        for routes in _routes.values():
            if path in routes.upload_limits:
                return routes.upload_limits[path]
    return None


def owner_namespace(channel: str) -> str:
    """The owner's namespace for this channel; "" when the package is not
    installed or the resolver fails (no conversation counts as the owner's)."""
    with _lock:
        resolve = _owner_namespaces.get(channel)
    if resolve is None:
        return ''
    try:
        value = resolve()
    except Exception:  # noqa: BLE001 - unreadable settings grant nothing
        return ''
    return value if isinstance(value, str) else ''
