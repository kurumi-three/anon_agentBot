"""The desktop assistant target and legacy helper target resolution.

New runs use a built-in pet target. Legacy mappings are retained for historical
sessions. Neither a role rename nor a provider change replaces the pet ID.
"""
from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from personai.workspace import member_profiles, members
from personai.providers import model_config
from personai.config import atomic_write_json, get_personai_dir, load_app_config
from personai.prompts.assistant_identity import ASSISTANT_ID, ASSISTANT_TARGET_ID, assistant_identity

DEFAULT_RUNTIME_KIND = "chat_api"
_TARGET_NAMESPACE = uuid.UUID("1be8be42-9742-4fc1-80ce-09442774860d")
_catalog_write_lock = threading.RLock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _stable_target_id(member_id: str) -> str:
    stable = uuid.uuid5(_TARGET_NAMESPACE, f"personai-member:{member_id}")
    return f"agent-target-{stable.hex}"


class AgentTargetCatalog:
    """Persistent Member -> AgentTarget mapping with live presentation data."""

    def __init__(
        self,
        *,
        member_source: Any = members,
        provider_source: Any = model_config,
        store_path: Optional[Path] = None,
    ) -> None:
        self._members = member_source
        self._providers = provider_source
        self._explicit_store_path = Path(store_path) if store_path else None

    def _store_path(self) -> Path:
        return self._explicit_store_path or (get_personai_dir() / "agent-targets.json")

    def _load_records(self) -> dict[str, dict]:
        try:
            raw = json.loads(self._store_path().read_text("utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return {}
        entries = raw.get("targets") if isinstance(raw, dict) else None
        if not isinstance(entries, list):
            return {}
        records: dict[str, dict] = {}
        for item in entries:
            if not isinstance(item, dict):
                continue
            member_id = str(item.get("memberId") or "").strip()
            target_id = str(item.get("id") or "").strip()
            if not member_id or not target_id:
                continue
            records[member_id] = {
                "id": target_id,
                "memberId": member_id,
                "runtimeKind": (
                    str(item.get("runtimeKind") or DEFAULT_RUNTIME_KIND).strip()
                    or DEFAULT_RUNTIME_KIND
                ),
                "enabled": bool(item.get("enabled", True)),
                "createdAt": str(item.get("createdAt") or _now_iso()),
            }
        return records

    def _save_records(self, records: dict[str, dict]) -> None:
        ordered = sorted(records.values(), key=lambda item: item["memberId"])
        atomic_write_json(
            self._store_path(),
            {"version": 1, "targets": ordered},
            trailing_newline=True,
        )

    def _ensure_records(self, member_list: list[dict]) -> dict[str, dict]:
        with _catalog_write_lock:
            records = self._load_records()
            changed = False
            for member in member_list:
                member_id = str(member.get("id") or "").strip()
                if not member_id or member_id in records:
                    continue
                records[member_id] = {
                    "id": _stable_target_id(member_id),
                    "memberId": member_id,
                    "runtimeKind": DEFAULT_RUNTIME_KIND,
                    "enabled": True,
                    "createdAt": _now_iso(),
                }
                changed = True
            if changed:
                self._save_records(records)
            return records

    def _resolve_active_provider(self, provider_id: str) -> Any:
        try:
            providers = list(self._providers.load_providers())
        except Exception:  # noqa: BLE001
            return None
        from personai.providers.model_config import is_non_chat_model
        providers = [
            provider for provider in providers
            if not is_non_chat_model(getattr(provider, "model", ""), getattr(provider, "name", ""))
        ]
        selected_id = provider_id
        if not selected_id:
            config = load_app_config()
            selected_id = str(config.get("selectedProviderId") or "").strip()
        if selected_id:
            match = next(
                (
                    provider
                    for provider in providers
                    if str(getattr(provider, "id", "")) == selected_id and bool(getattr(provider, "enabled", True))
                ),
                None,
            )
            if match is not None:
                return match
        return next(
            (provider for provider in providers if bool(getattr(provider, "enabled", True))),
            None,
        )

    def _default_model(self, provider_id: str) -> str:
        active = self._resolve_active_provider(provider_id)
        return str(getattr(active, "model", "") or "") if active is not None else ""

    def _supports_tools(self, provider_id: str) -> bool:
        active = self._resolve_active_provider(provider_id)
        if active is None:
            return True
        return bool(getattr(active, "supports_tools", True))

    def _project(self, member: dict, record: dict) -> dict:
        provider_id = str(member.get("providerId") or "").strip()
        profile = member_profiles.normalized_member_profile(member)
        return {
            "id": record["id"],
            "memberId": str(member.get("id") or ""),
            "name": str(member.get("name") or ""),
            "runtimeKind": record["runtimeKind"],
            "providerId": provider_id,
            "defaultModel": self._default_model(provider_id),
            "enabled": bool(record["enabled"]),
            "capabilities": {
                "streaming": True,
                "cancel": True,
                "multiTurn": True,
                "resume": True,
                # 只读 function calling；全局 tools.enabled=false 或该模型关闭工具调用时关掉
                "tools": self._supports_tools(provider_id),
            },
            # Presentation hints are copied for clients, but remain owned by Member.
            "description": profile["description"],
            "instructions": profile["instructions"],
            "callConditions": list(profile["callConditions"]),
            "profilePresetId": profile["profilePresetId"],
            "profileRevision": profile["profileRevision"],
            # Kept for clients that predate structured helper profiles.
            "persona": profile["description"],
            "avatar": dict(member.get("avatar") or {}),
            "tint": str(member.get("tint") or ""),
        }

    def list_targets(self) -> list[dict]:
        return [self.assistant_target()]

    def _legacy_targets(self) -> list[dict]:
        member_list = list(self._members.list_members(seed_defaults=False)
                           if self._members is members else self._members.list_members())
        records = self._ensure_records(member_list)
        return [
            self._project(member, records[str(member.get("id") or "")])
            for member in member_list
            if str(member.get("id") or "") in records
        ]

    def assistant_target(self) -> dict:
        """Built-in target: no helper file, seeding or per-helper role required."""
        identity = assistant_identity()
        return {
            **identity,
            "id": ASSISTANT_TARGET_ID,
            "assistantId": ASSISTANT_ID,
            "memberId": ASSISTANT_ID,
            "runtimeKind": DEFAULT_RUNTIME_KIND,
            "providerId": "",
            "defaultModel": self._default_model(""),
            "enabled": True,
            "capabilities": {
                "streaming": True, "cancel": True, "multiTurn": True,
                "resume": True, "tools": self._supports_tools(""),
            },
            "avatar": {},
        }

    def get_target(self, target_id: str) -> Optional[dict]:
        normalized_id = str(target_id or "").strip()
        if normalized_id == ASSISTANT_TARGET_ID:
            return self.assistant_target()
        if not normalized_id:
            return None
        return next(
            (target for target in self._legacy_targets() if target["id"] == normalized_id),
            None,
        )

    def resolve_target_for_member(self, member_id: str) -> Optional[dict]:
        normalized_id = str(member_id or "").strip()
        if normalized_id == ASSISTANT_ID:
            return self.assistant_target()
        if not normalized_id:
            return None
        member = self._members.get_member(normalized_id)
        if member is None:
            return None
        records = self._ensure_records([member])
        return self._project(member, records[normalized_id])

    def set_target_enabled(self, target_id: str, enabled: bool) -> Optional[dict]:
        target = self.get_target(target_id)
        if target is None:
            return None
        member_id = target["memberId"]
        with _catalog_write_lock:
            records = self._load_records()
            record = records.get(member_id)
            if record is None:
                return None
            record["enabled"] = bool(enabled)
            self._save_records(records)
        return self.get_target(target_id)


_default_catalog = AgentTargetCatalog()


def get_agent_target_catalog() -> AgentTargetCatalog:
    return _default_catalog


def list_targets() -> list[dict]:
    return _default_catalog.list_targets()


def get_target(target_id: str) -> Optional[dict]:
    return _default_catalog.get_target(target_id)


def resolve_target_for_member(member_id: str) -> Optional[dict]:
    return _default_catalog.resolve_target_for_member(member_id)


def set_target_enabled(target_id: str, enabled: bool) -> Optional[dict]:
    return _default_catalog.set_target_enabled(target_id, enabled)
