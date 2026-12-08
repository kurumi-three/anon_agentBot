"""Unified JSON configuration schema versioning and forward-safe migrations.

Every managed JSON configuration file declares an integer ``schemaVersion``.
- Older documents (v0 without ``schemaVersion``, or vN < current) run ordered
  idempotent migrations without dropping unknown fields.
- Newer documents written by a future PersonAI version (``schemaVersion`` >
  current) are never downgraded: reads emit a one-time warning and preserve all
  fields, and writes keep both the higher ``schemaVersion`` and any unknown
  fields from disk so an older binary never silently wipes newer settings.
"""
from __future__ import annotations

import copy
import json
import logging
from dataclasses import dataclass
from pathlib import Path
import threading
from typing import Any, Callable, Collection, Mapping

from personai.common.storage import atomic_write_json, json_transaction, read_json

_log = logging.getLogger("personai.common.json_schema")

SCHEMA_VERSION_KEY = "schemaVersion"


@dataclass(frozen=True)
class SchemaMigration:
    """Single ordered upgrade step from ``from_version`` to ``to_version``."""

    from_version: int
    to_version: int
    description: str
    migrate: Callable[[dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True)
class SchemaSpec:
    """Registered schema definition for a JSON object document."""

    name: str
    current_version: int
    migrations: tuple[SchemaMigration, ...] = ()


@dataclass(frozen=True)
class MigrationReport:
    """Outcome of inspecting or migrating a JSON document."""

    name: str
    original_version: int
    resulting_version: int
    supported_version: int
    applied_steps: tuple[str, ...] = ()
    newer_than_supported: bool = False


SCHEMAS: dict[str, SchemaSpec] = {
    "app-config.json": SchemaSpec(name="app-config.json", current_version=1),
    "sidecar-config.json": SchemaSpec(name="sidecar-config.json", current_version=1),
}

_warn_lock = threading.Lock()
_warned_newer: set[tuple[str, int, int]] = set()


def read_schema_version(data: Any) -> int:
    """Return a positive integer ``schemaVersion`` from a mapping, or 0."""
    if not isinstance(data, Mapping):
        return 0
    raw = data.get(SCHEMA_VERSION_KEY)
    if type(raw) is int and raw >= 1:
        return raw
    return 0


def get_schema_spec(
    name: str,
    *,
    registry: Mapping[str, SchemaSpec] | None = None,
) -> SchemaSpec:
    table = SCHEMAS if registry is None else registry
    spec = table.get(name)
    if spec is None:
        raise KeyError(f"Unknown JSON schema: {name}")
    return spec


def _warn_newer_once(name: str, document_version: int, supported_version: int) -> None:
    key = (name, document_version, supported_version)
    with _warn_lock:
        if key in _warned_newer:
            return
        _warned_newer.add(key)
    _log.warning(
        "配置 %s 的 schemaVersion=%d 高于当前程序支持的版本 %d；已保留未知字段且不会降级版本号。",
        name,
        document_version,
        supported_version,
    )


def migrate_document(
    name: str,
    data: Mapping[str, Any],
    *,
    stamp_version: bool = False,
    registry: Mapping[str, SchemaSpec] | None = None,
) -> tuple[dict[str, Any], MigrationReport]:
    """Return a migrated deep copy of ``data`` plus a structured report.

    Unknown fields are always preserved. Documents newer than ``current_version``
    are returned unchanged with ``newer_than_supported=True``.
    """
    spec = get_schema_spec(name, registry=registry)
    doc: dict[str, Any] = copy.deepcopy(dict(data)) if isinstance(data, Mapping) else {}
    original_version = read_schema_version(doc)

    if original_version > spec.current_version:
        _warn_newer_once(spec.name, original_version, spec.current_version)
        return doc, MigrationReport(
            name=spec.name,
            original_version=original_version,
            resulting_version=original_version,
            supported_version=spec.current_version,
            newer_than_supported=True,
        )

    version = original_version
    applied: list[str] = []
    if version < spec.current_version:
        by_from = {step.from_version: step for step in spec.migrations}
        visited: set[int] = set()
        while version < spec.current_version:
            if version in visited:
                raise RuntimeError(f"Cyclic migration detected for {spec.name} at v{version}")
            visited.add(version)
            step = by_from.get(version)
            if step is None:
                version = spec.current_version
                break
            if step.to_version <= version:
                raise RuntimeError(
                    f"Migration for {spec.name} must advance version ({version} -> {step.to_version})"
                )
            migrated = step.migrate(copy.deepcopy(doc))
            if not isinstance(migrated, dict):
                raise RuntimeError(f"Migration for {spec.name} v{version}->v{step.to_version} must return dict")
            doc = migrated
            version = step.to_version
            applied.append(step.description)

    if stamp_version or original_version > 0 or applied:
        doc[SCHEMA_VERSION_KEY] = version

    return doc, MigrationReport(
        name=spec.name,
        original_version=original_version,
        resulting_version=version,
        supported_version=spec.current_version,
        applied_steps=tuple(applied),
        newer_than_supported=False,
    )


def _merge_newer_fields(
    incoming: dict[str, Any],
    existing: Mapping[str, Any],
    *,
    allow_removals: frozenset[str],
    prefix: str = "",
) -> None:
    """Restore fields from a newer-schema disk file absent in an older writer's payload."""
    for key, value in existing.items():
        if key == SCHEMA_VERSION_KEY and not prefix:
            continue
        full_key = f"{prefix}.{key}" if prefix else key
        if full_key in allow_removals:
            continue
        if key not in incoming:
            incoming[key] = copy.deepcopy(value)
        elif isinstance(incoming[key], dict) and isinstance(value, Mapping):
            _merge_newer_fields(
                incoming[key],
                value,
                allow_removals=allow_removals,
                prefix=full_key,
            )


def prepare_for_write(
    name: str,
    data: Mapping[str, Any],
    existing: Mapping[str, Any] | None = None,
    *,
    allow_removals: Collection[str] | None = None,
    registry: Mapping[str, SchemaSpec] | None = None,
) -> dict[str, Any]:
    """Stamp ``schemaVersion`` and preserve future-version fields from ``existing``."""
    spec = get_schema_spec(name, registry=registry)
    payload = copy.deepcopy(dict(data)) if isinstance(data, Mapping) else {}
    existing_version = read_schema_version(existing) if isinstance(existing, Mapping) else 0
    incoming_version = read_schema_version(payload)

    if isinstance(existing, Mapping) and existing_version > spec.current_version:
        _warn_newer_once(spec.name, existing_version, spec.current_version)
        _merge_newer_fields(
            payload,
            existing,
            allow_removals=frozenset(allow_removals or ()),
        )

    payload[SCHEMA_VERSION_KEY] = max(spec.current_version, incoming_version, existing_version)
    return payload


def _read_existing_dict(path: Path) -> dict[str, Any] | None:
    try:
        raw = read_json(path, cached=False)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    return raw if isinstance(raw, dict) else None


def write_versioned_json(
    path: Path | str,
    schema_name: str,
    data: Mapping[str, Any],
    *,
    allow_removals: Collection[str] | None = None,
    registry: Mapping[str, SchemaSpec] | None = None,
) -> dict[str, Any]:
    """Atomically write a versioned JSON object, preserving newer-schema fields on disk."""
    target = Path(path)
    with json_transaction(target):
        existing = _read_existing_dict(target)
        prepared = prepare_for_write(
            schema_name,
            data,
            existing=existing,
            allow_removals=allow_removals,
            registry=registry,
        )
        atomic_write_json(target, prepared)
        return prepared


def update_versioned_json(
    path: Path | str,
    schema_name: str,
    update: Callable[[dict[str, Any]], Any],
    *,
    allow_removals: Collection[str] | None = None,
    registry: Mapping[str, SchemaSpec] | None = None,
) -> dict[str, Any]:
    """Serialized read -> migrate -> mutate -> forward-safe write transaction."""
    target = Path(path)
    with json_transaction(target):
        try:
            raw = read_json(target, cached=False)
        except FileNotFoundError:
            raw = {}
        if not isinstance(raw, dict):
            raise ValueError("配置文件必须是 JSON 对象")
        current, _report = migrate_document(schema_name, raw, registry=registry)
        update(current)
        prepared = prepare_for_write(
            schema_name,
            current,
            existing=raw,
            allow_removals=allow_removals,
            registry=registry,
        )
        atomic_write_json(target, prepared)
        return prepared


def schema_diagnostics(
    data_dir: Path | str,
    *,
    registry: Mapping[str, SchemaSpec] | None = None,
) -> dict[str, dict[str, Any]]:
    """Inspect registered JSON config files in ``data_dir`` without mutating them."""
    root = Path(data_dir)
    table = SCHEMAS if registry is None else registry
    summary: dict[str, dict[str, Any]] = {}
    for name, spec in table.items():
        path = root / name
        if not path.is_file():
            summary[name] = {
                "exists": False,
                "diskVersion": None,
                "supportedVersion": spec.current_version,
                "status": "missing",
            }
            continue
        try:
            raw = read_json(path, cached=False)
        except (json.JSONDecodeError, OSError):
            summary[name] = {
                "exists": True,
                "diskVersion": None,
                "supportedVersion": spec.current_version,
                "status": "unreadable",
            }
            continue
        if not isinstance(raw, dict):
            summary[name] = {
                "exists": True,
                "diskVersion": None,
                "supportedVersion": spec.current_version,
                "status": "invalid_type",
            }
            continue
        disk_version = read_schema_version(raw)
        if disk_version > spec.current_version:
            status = "newer_than_supported"
        elif disk_version < spec.current_version:
            status = "legacy"
        else:
            status = "current"
        summary[name] = {
            "exists": True,
            "diskVersion": disk_version,
            "supportedVersion": spec.current_version,
            "status": status,
        }
    return summary
