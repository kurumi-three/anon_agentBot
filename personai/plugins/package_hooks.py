"""What an installed plugin package provides to the core (decision 0014).

Registered when the plugin service loads the package, whether or not the
plugin is enabled or running: settings, the routes that manage the plugin's
own data, and data-format answers the core needs for old sessions. Turning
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


_lock = threading.Lock()
_sections: dict[str, SettingsSection] = {}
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
