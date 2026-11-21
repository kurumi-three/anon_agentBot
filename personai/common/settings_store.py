"""Pure storage helpers for model and vision settings."""

from __future__ import annotations

import json
import random
import time
from functools import wraps
from dataclasses import dataclass
from typing import Any

from personai.config import atomic_write_json, ensure_personai_dir
from personai.common.log import get_logger
from personai.common.secret_store import ProviderSecretStore, SecretStoreError

_log = get_logger("settings_store")
from personai.common.json_schema import update_versioned_json, write_versioned_json
from personai.common.storage import APP_CONFIG_LOCK, read_json

_settings_lock = APP_CONFIG_LOCK


def _serialized(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        with _settings_lock:
            return function(*args, **kwargs)
    return wrapped


@dataclass
class ProviderSettings:
    providers: list[dict[str, Any]]
    selected_provider_id: str | None
    app_config: dict[str, Any]


VISION_DEFAULTS = {
    "enabled": False,
    "ocr_fallback_enabled": False,
    "interval_seconds": 30,
    "min_change_threshold": 0.05,
    "vision_provider_id": None,
}


def _read_json(name: str, default):
    path = ensure_personai_dir() / name
    try:
        return read_json(path)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def _write_json(name: str, data) -> None:
    """原子性写入（先写临时文件再替换），防止写一半崩溃留下损坏的 JSON。"""
    atomic_write_json(ensure_personai_dir() / name, data)


def normalize_base_url(url: str) -> str:
    value = url.strip().rstrip("/")
    if not value:
        return ""
    if value.endswith("/v1"):
        return value
    return f"{value}/v1"


def new_provider_id() -> str:
    stamp = int(time.time() * 1000)
    suffix = "".join(random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(5))
    return f"p_{stamp:x}_{suffix}"


def _provider_secret_store() -> ProviderSecretStore:
    return ProviderSecretStore()


def _balance_token_store() -> ProviderSecretStore:
    """A relay site's access token for its balance query, encrypted like API keys, never in JSON."""
    from personai.config import get_personai_dir
    return ProviderSecretStore(get_personai_dir() / "balance-secrets.json", service="PersonAI balance")


def _attach_balance_tokens(providers: list[dict[str, Any]]) -> None:
    store = _balance_token_store()
    try:
        tokens, _ids = store.load_all()
    except SecretStoreError as exc:
        _log.warning("读取余额访问令牌失败: %s", exc)
        tokens = {}
    for provider in providers:
        token = tokens.get(str(provider.get("id") or ""), "")
        if token:
            provider["balanceToken"] = token


def _save_balance_tokens(providers: list[dict[str, Any]]) -> None:
    """``balanceToken`` set: store it; set to "": remove it; absent: keep what is stored."""
    store = _balance_token_store()
    valid = {str(p.get("id") or "") for p in providers if str(p.get("id") or "")}
    if not store.available:
        if any(p.get("balanceToken") for p in providers):
            raise SecretStoreError("安全密钥存储不可用，无法保存余额访问令牌。")
        return
    updates = {str(p["id"]): str(p["balanceToken"]) for p in providers
               if str(p.get("id") or "") in valid and "balanceToken" in p}
    store.update(updates, valid_ids=valid, preserve_ids=valid - set(updates))


def _provider_for_disk(
    provider: dict[str, Any],
    stored_secret_ids: set[str],
) -> dict[str, Any]:
    item = dict(provider)
    provider_id = str(item.get("id") or "")
    item.pop("apiKey", None)
    item.pop("apiKeyStored", None)
    item.pop("balanceToken", None)
    if provider_id in stored_secret_ids:
        item["apiKeyStored"] = True
    return item


@_serialized
def load_provider_settings() -> ProviderSettings:
    raw_providers = _read_json("model-providers.json", [])
    if not isinstance(raw_providers, list):
        raw_providers = []
    raw_providers = [dict(p) for p in raw_providers if isinstance(p, dict)]

    store = _provider_secret_store()
    try:
        secret_values, encrypted_ids = store.load_all()
    except SecretStoreError as exc:
        _log.warning("读取 Provider 安全密钥失败: %s", exc)
        secret_values = {}
        # Decryption can fail after a Windows account/credential change. Keep
        # the opaque payloads during migration instead of deleting them.
        encrypted_ids = store.encrypted_ids()

    providers: list[dict[str, Any]] = []
    legacy_updates: dict[str, str] = {}
    legacy_fields: set[str] = set()
    valid_ids = {
        str(provider.get("id") or "")
        for provider in raw_providers
        if str(provider.get("id") or "")
    }
    for raw in raw_providers:
        provider = dict(raw)
        provider_id = str(provider.get("id") or "")
        if "apiKey" in raw and provider_id:
            legacy_fields.add(provider_id)
            legacy_value = str(raw.get("apiKey") or "")
            if legacy_value:
                legacy_updates[provider_id] = legacy_value
        key = str(raw.get("apiKey") or "") or secret_values.get(
            provider_id,
            "",
        )
        provider["apiKey"] = key
        if key or bool(raw.get("apiKeyStored")):
            provider["apiKeyStored"] = True
        provider.pop("balanceToken", None)  # never read from the JSON
        providers.append(provider)

    # One-time migration: encrypt legacy plaintext first, then sanitize JSON.
    # If DPAPI fails, leave the original file untouched so no key is lost.
    if store.available and legacy_fields:
        try:
            stored_ids = store.update(
                legacy_updates,
                valid_ids=valid_ids,
                preserve_ids=encrypted_ids - set(legacy_updates),
            )
            _write_json(
                "model-providers.json",
                [
                    _provider_for_disk(provider, stored_ids)
                    for provider in providers
                ],
            )
            for provider in providers:
                provider_id = str(provider.get("id") or "")
                if provider_id in stored_ids:
                    provider["apiKeyStored"] = True
                else:
                    provider.pop("apiKeyStored", None)
        except SecretStoreError as exc:
            _log.warning("迁移 Provider 明文密钥失败，保留旧配置: %s", exc)

    app_config = _read_json("app-config.json", {})
    if not isinstance(app_config, dict):
        app_config = {}

    _attach_balance_tokens(providers)
    return ProviderSettings(
        providers=providers,
        selected_provider_id=app_config.get("selectedProviderId"),
        app_config=app_config,
    )


@_serialized
def save_provider_settings(settings: ProviderSettings) -> None:
    valid_ids = {
        str(p.get("id") or "")
        for p in settings.providers
        if str(p.get("id") or "")
    }

    def set_or_remove(target: dict[str, Any], key: str, value: str | None) -> None:
        if value and value in valid_ids:
            target[key] = value
        else:
            target.pop(key, None)

    set_or_remove(settings.app_config, "selectedProviderId", settings.selected_provider_id)
    _save_balance_tokens(settings.providers)

    store = _provider_secret_store()
    if store.available:
        _plain, existing_ids = store.load_all()
        updates: dict[str, str] = {}
        preserve_ids: set[str] = set()
        for provider in settings.providers:
            provider_id = str(provider.get("id") or "")
            if not provider_id:
                continue
            api_key = str(provider.get("apiKey") or "")
            if api_key:
                updates[provider_id] = api_key
            elif provider.get("apiKeyStored") and provider_id in existing_ids:
                preserve_ids.add(provider_id)
            else:
                updates[provider_id] = ""
        stored_ids = store.update(
            updates,
            valid_ids=valid_ids,
            preserve_ids=preserve_ids,
        )
        providers_for_disk = [
            _provider_for_disk(provider, stored_ids)
            for provider in settings.providers
        ]
    else:
        # Cross-platform development fallback. Windows releases always take
        # the DPAPI path above and never persist plaintext here.
        providers_for_disk = []
        for provider in settings.providers:
            item = dict(provider)
            item.pop("apiKeyStored", None)
            item.pop("balanceToken", None)
            providers_for_disk.append(item)

    _write_json("model-providers.json", providers_for_disk)
    write_versioned_json(
        ensure_personai_dir() / "app-config.json",
        "app-config.json",
        settings.app_config,
        allow_removals=("selectedProviderId",),
    )


@_serialized
def save_app_config(app_config: dict[str, Any]) -> None:
    write_versioned_json(
        ensure_personai_dir() / "app-config.json",
        "app-config.json",
        app_config,
    )


def load_vision_settings() -> dict[str, Any]:
    """读 sidecar-config.json 的 vision_watcher 段，缺省补全默认值。"""
    cfg = _read_json("sidecar-config.json", {})
    vision = cfg.get("vision_watcher") if isinstance(cfg, dict) else None
    merged = dict(VISION_DEFAULTS)
    if isinstance(vision, dict):
        merged.update(vision)
    return merged


def save_vision_settings(vision: dict[str, Any]) -> None:
    """只更新 vision_watcher 段，保留 sidecar-config.json 中其他模块的配置。"""
    def update(cfg):
        existing = cfg.get("vision_watcher")
        merged = dict(existing) if isinstance(existing, dict) else {}
        merged.update(vision)
        cfg["vision_watcher"] = merged
    update_versioned_json(
        ensure_personai_dir() / "sidecar-config.json",
        "sidecar-config.json",
        update,
    )
