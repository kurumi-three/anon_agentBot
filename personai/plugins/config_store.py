"""Declarative plugin configuration & encrypted secret storage (ADR 0029 M2).

Security invariants:
- Non-secret values live in ``<plugins_root>/config/<plugin-id>.json`` (schemaVersion=1).
- Secret values live in ``<plugins_root>/plugin-secrets.json`` via ``ProviderSecretStore``
  (Windows DPAPI / configured protector); plaintext secrets are never written to plain JSON,
  never returned to admin snapshots, and never logged.
- Reserved system/Python/PersonAI environment variables can never be overwritten.
- HTTP header ``${key}`` placeholders resolve strictly against declared ``configSchema`` keys,
  never against host ``os.environ``.
- Sandboxed ``python-stdio`` launches never receive secret values.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from personai.common.secret_store import ProviderSecretStore, SecretStoreError
from personai.config import atomic_write_json

from .package import ID_RE, PluginError, finite_config_number, is_reserved_env_name, reject_link

_PLACEHOLDER_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_MAX_CONFIG_BYTES = 128_000


def _normalize_choices(raw_choices: list) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for item in raw_choices:
        if isinstance(item, str):
            out.append({"id": item, "label": item})
        elif isinstance(item, dict):
            out.append({"id": str(item["id"]), "label": str(item["label"])})
    return out


def schema_fields(manifest: dict) -> list[dict[str, Any]]:
    """Return normalized ``configSchema`` entries for API/UI consumption."""
    raw = manifest.get("configSchema")
    if not isinstance(raw, list) or not raw:
        return []
    normalized: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        field_type = str(item.get("type") or "string")
        entry: dict[str, Any] = {
            "key": str(item["key"]),
            "label": str(item["label"]),
            "type": field_type,
            "required": bool(item.get("required", False)),
            "hint": str(item.get("hint") or ""),
        }
        if field_type == "select":
            choices = _normalize_choices(item.get("choices") or [])
            entry["choices"] = choices
            default = item.get("default")
            entry["default"] = default if isinstance(default, str) else (choices[0]["id"] if choices else "")
        elif field_type == "boolean":
            entry["default"] = bool(item.get("default", False))
        elif field_type == "number":
            default = item.get("default")
            entry["default"] = default if finite_config_number(default) else 0
        elif field_type == "secret":
            entry["default"] = ""
        else:
            entry["default"] = str(item.get("default") or "")
        if "env" in item:
            entry["env"] = str(item["env"])
        if "header" in item:
            entry["header"] = str(item["header"])
        normalized.append(entry)
    return normalized


def _format_scalar(field_type: str, value: Any) -> str:
    if field_type == "boolean":
        return "true" if value else "false"
    if field_type == "number":
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value)
    return str(value or "")


def _is_missing(field: dict[str, Any], value: Any, stored_secrets: set[str]) -> bool:
    if not field.get("required"):
        return False
    ftype = field["type"]
    if ftype == "secret":
        return field["key"] not in stored_secrets
    if ftype in ("string", "select"):
        return not isinstance(value, str) or not value.strip()
    if ftype == "number":
        return not finite_config_number(value)
    if ftype == "boolean":
        return type(value) is not bool
    return False


class PluginConfigStore:
    """Per-plugin configuration and encrypted credential store under ``<plugins_root>``."""

    def __init__(self, root: Path, *, secret_store: ProviderSecretStore | None = None):
        self.root = Path(root).absolute()
        self._secrets = secret_store or ProviderSecretStore(
            path=self.root / "plugin-secrets.json",
            service="PersonAI-Plugins",
        )

    def _config_path(self, plugin_id: str) -> Path:
        if not isinstance(plugin_id, str) or not ID_RE.fullmatch(plugin_id):
            raise PluginError("无效的插件 ID。")
        config_dir = self.root / "config"
        path = config_dir / f"{plugin_id}.json"
        base = self.root.resolve()
        if not path.resolve().is_relative_to(base):
            raise PluginError("插件配置路径超出管理目录。")
        for item in (self.root, config_dir, path):
            if item.exists() or item.is_symlink():
                reject_link(item)
        return path

    def _read_plain(self, plugin_id: str) -> dict[str, Any]:
        path = self._config_path(plugin_id)
        if not path.exists():
            return {}
        try:
            if path.stat().st_size > _MAX_CONFIG_BYTES:
                raise ValueError("config too large")
            raw = json.loads(path.read_text("utf-8"))
            if not isinstance(raw, dict) or raw.get("schemaVersion") != 1:
                raise ValueError("invalid schema")
            values = raw.get("values")
            if not isinstance(values, dict):
                raise ValueError("invalid values")
            return dict(values)
        except (OSError, ValueError) as exc:
            raise PluginError(f"插件「{plugin_id}」的配置文件损坏，请检查或重新保存。") from exc

    def _secret_key(self, plugin_id: str, field_key: str) -> str:
        return f"{plugin_id}:{field_key}"

    def _stored_secret_keys(self, plugin_id: str, fields: list[dict[str, Any]]) -> set[str]:
        secret_fields = [f["key"] for f in fields if f["type"] == "secret"]
        if not secret_fields:
            return set()
        try:
            encrypted = self._secrets.encrypted_ids()
        except SecretStoreError as exc:
            raise PluginError(f"无法读取插件安全密钥索引：{exc}") from exc
        return {k for k in secret_fields if self._secret_key(plugin_id, k) in encrypted}

    def snapshot(self, plugin_id: str, manifest: dict) -> dict[str, Any]:
        """Return safe, secret-free config state and revision for admin UI."""
        fields = schema_fields(manifest)
        if not fields:
            rev = hashlib.sha256(b"empty").hexdigest()[:16]
            return {
                "fields": [],
                "values": {},
                "storedSecrets": [],
                "missingRequired": [],
                "revision": rev,
            }
        plain = self._read_plain(plugin_id)
        stored_secrets = self._stored_secret_keys(plugin_id, fields)
        public_values: dict[str, Any] = {}
        missing: list[str] = []
        for field in fields:
            key = field["key"]
            ftype = field["type"]
            if ftype == "secret":
                public_values[key] = ""
                if _is_missing(field, "", stored_secrets):
                    missing.append(key)
            else:
                val = plain.get(key, field["default"])
                public_values[key] = val
                if _is_missing(field, val, stored_secrets):
                    missing.append(key)
        stored_sorted = sorted(stored_secrets)
        rev_payload = json.dumps(
            {"values": public_values, "storedSecrets": stored_sorted},
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
        return {
            "fields": fields,
            "values": public_values,
            "storedSecrets": stored_sorted,
            "missingRequired": missing,
            "revision": hashlib.sha256(rev_payload).hexdigest()[:16],
        }

    def save(
        self,
        plugin_id: str,
        manifest: dict,
        values: dict[str, Any],
        *,
        clear_secrets: list[str] | set[str] | tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """Validate and persist non-secret config + encrypted secrets."""
        fields = schema_fields(manifest)
        if not fields:
            if values or clear_secrets:
                raise PluginError("该插件未声明 configSchema，不能保存配置。")
            return self.snapshot(plugin_id, manifest)
        if not isinstance(values, dict):
            raise PluginError("配置值必须是对象。")
        by_key = {f["key"]: f for f in fields}
        unknown = set(values) - set(by_key)
        if unknown:
            raise PluginError("包含未声明的配置字段：" + ", ".join(sorted(unknown)))
        clear_set = {str(k) for k in clear_secrets}
        bad_clear = [k for k in clear_set if k not in by_key or by_key[k]["type"] != "secret"]
        if bad_clear:
            raise PluginError("只能清除已声明的敏感凭据字段。")

        existing_plain = self._read_plain(plugin_id)
        new_plain: dict[str, Any] = {}
        secret_updates: dict[str, str] = {}
        preserve_secret_keys: set[str] = set()

        for field in fields:
            key = field["key"]
            ftype = field["type"]
            has_header = bool(field.get("header"))
            if ftype == "secret":
                sk = self._secret_key(plugin_id, key)
                if key in clear_set:
                    secret_updates[sk] = ""
                    continue
                incoming = values.get(key)
                if incoming is None or incoming == "":
                    preserve_secret_keys.add(sk)
                else:
                    if not isinstance(incoming, str) or len(incoming) > 4000:
                        raise PluginError(f"敏感配置项「{field['label']}」必须是至多 4000 字符的字符串。")
                    if has_header and any(ch in incoming for ch in "\r\n"):
                        raise PluginError(f"请求头配置项「{field['label']}」不能包含换行符。")
                    secret_updates[sk] = incoming
                continue

            if key in values:
                val = values[key]
            else:
                val = existing_plain.get(key, field["default"])

            if ftype == "boolean":
                if type(val) is not bool:
                    raise PluginError(f"配置项「{field['label']}」必须是布尔值。")
            elif ftype == "number":
                if not finite_config_number(val):
                    raise PluginError(f"配置项「{field['label']}」必须是有限数字。")
            elif ftype == "select":
                valid_choices = {c["id"] for c in field.get("choices", [])}
                if not isinstance(val, str) or val not in valid_choices:
                    raise PluginError(f"配置项「{field['label']}」的值不在可选范围内。")
            else:  # string
                if not isinstance(val, str) or len(val) > 2000:
                    raise PluginError(f"配置项「{field['label']}」必须是至多 2000 字符的字符串。")
                if has_header and any(ch in val for ch in "\r\n"):
                    raise PluginError(f"请求头配置项「{field['label']}」不能包含换行符。")
            new_plain[key] = val

        # Persist secrets first so a secret-store failure never leaves partial plain config mismatch.
        secret_fields = [f for f in fields if f["type"] == "secret"]
        if secret_fields and secret_updates:
            try:
                existing_all = self._secrets.encrypted_ids()
                plugin_secret_ids = {self._secret_key(plugin_id, f["key"]) for f in secret_fields}
                other_ids = existing_all - plugin_secret_ids
                self._secrets.update(
                    secret_updates,
                    valid_ids=existing_all | plugin_secret_ids,
                    preserve_ids=other_ids | preserve_secret_keys,
                )
            except SecretStoreError as exc:
                raise PluginError(f"保存加密凭据失败：{exc}") from exc

        path = self._config_path(plugin_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, {"schemaVersion": 1, "values": new_plain})
        return self.snapshot(plugin_id, manifest)

    def resolve_runtime(
        self,
        plugin_id: str,
        manifest: dict,
        *,
        sandboxed: bool = False,
    ) -> tuple[dict[str, str], dict[str, str], tuple[str, ...]]:
        """Resolve runtime env vars, HTTP headers, and injected secret values for redaction.

        Returns ``(env_map, header_map, secret_values)``.
        """
        runtime = manifest.get("runtime") or {}
        kind = runtime.get("kind")
        base_headers = dict(runtime.get("headers") or {}) if kind == "http" else {}
        fields = schema_fields(manifest)

        if not fields:
            # Even without configSchema, reject dangling ${...} template refs in HTTP headers.
            if kind == "http":
                for hval in base_headers.values():
                    match = _PLACEHOLDER_RE.search(hval)
                    if match:
                        raise PluginError(f"请求头引用了未在 configSchema 中声明的字段：${{{match.group(1)}}}")
            return {}, base_headers, ()

        plain = self._read_plain(plugin_id)
        secret_fields = [f for f in fields if f["type"] == "secret"]
        decrypted_secrets: dict[str, str] = {}
        if secret_fields:
            if sandboxed:
                if any(f.get("required") for f in secret_fields):
                    raise PluginError("受限沙箱模式不允许注入敏感凭据，请在信任模式下使用此插件。")
            else:
                try:
                    all_plain, _ = self._secrets.load_all()
                except SecretStoreError as exc:
                    raise PluginError(f"读取插件加密凭据失败：{exc}") from exc
                for f in secret_fields:
                    val = all_plain.get(self._secret_key(plugin_id, f["key"]), "")
                    if val:
                        decrypted_secrets[f["key"]] = val

        effective: dict[str, Any] = {}
        missing_labels: list[str] = []
        for field in fields:
            key = field["key"]
            ftype = field["type"]
            if ftype == "secret":
                val = decrypted_secrets.get(key, "")
                effective[key] = val
                if field.get("required") and not val:
                    missing_labels.append(field["label"])
            else:
                val = plain.get(key, field["default"])
                effective[key] = val
                if _is_missing(field, val, set()):
                    missing_labels.append(field["label"])

        if missing_labels:
            raise PluginError("插件缺少必填配置：" + "、".join(missing_labels) + "。请先在插件设置中填写。")

        env_map: dict[str, str] = {}
        header_map: dict[str, str] = {}
        injected_secrets: list[str] = []

        if kind in ("python-stdio", "command-stdio"):
            for field in fields:
                env_name = field.get("env")
                if not env_name:
                    continue
                if is_reserved_env_name(env_name):
                    raise PluginError(f"拒绝覆盖系统保留环境变量：{env_name}。")
                ftype = field["type"]
                if ftype == "secret" and sandboxed:
                    continue
                val = effective[field["key"]]
                formatted = _format_scalar(ftype, val)
                if ftype in ("string", "secret", "select") and not formatted:
                    continue
                env_map[env_name] = formatted
                if ftype == "secret" and formatted:
                    injected_secrets.append(formatted)
        elif kind == "http":
            by_key = {f["key"]: f for f in fields}

            def _expand_placeholder(match: re.Match[str]) -> str:
                ref = match.group(1)
                if ref not in by_key:
                    raise PluginError(f"请求头引用了未在 configSchema 中声明的字段：${{{ref}}}")
                ref_field = by_key[ref]
                formatted = _format_scalar(ref_field["type"], effective[ref])
                if not formatted:
                    raise PluginError(f"请求头依赖的配置项「{ref_field['label']}」尚未填写，请先完成配置。")
                if any(ch in formatted for ch in "\r\n"):
                    raise PluginError(f"请求头配置项「{ref_field['label']}」不能包含换行符。")
                if ref_field["type"] == "secret":
                    injected_secrets.append(formatted)
                return formatted

            for hname, hval in base_headers.items():
                expanded = _PLACEHOLDER_RE.sub(_expand_placeholder, hval)
                if any(ch in expanded for ch in "\r\n"):
                    raise PluginError(f"请求头 {hname} 包含非法换行符。")
                header_map[hname] = expanded

            for field in fields:
                hname = field.get("header")
                if not hname:
                    continue
                formatted = _format_scalar(field["type"], effective[field["key"]])
                if not formatted:
                    continue
                if any(ch in formatted for ch in "\r\n"):
                    raise PluginError(f"请求头配置项「{field['label']}」不能包含换行符。")
                header_map[hname] = formatted
                if field["type"] == "secret":
                    injected_secrets.append(formatted)

        # Deduplicate while preserving order for output redaction.
        unique_secrets = tuple(dict.fromkeys(s for s in injected_secrets if s))
        return env_map, header_map, unique_secrets
