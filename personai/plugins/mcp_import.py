"""Import standard ``mcpServers`` JSON snippets into PersonAI plugin manifests.

Accepts the de-facto standard format used by Claude Desktop, Cursor, Cline,
Cherry Studio and VS Code (``{"mcpServers": {...}}`` or ``{"servers": {...}}``)
and converts each entry into a validated PersonAI ``schemaVersion: 1`` manifest.
Imported plugins always start disabled and still require explicit user trust.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .package import ID_RE, PluginError, manifest_from, validate_http_url

MAX_IMPORT_SERVERS = 16


def normalize_server_id(raw_name: str, used: set[str]) -> str:
    """Convert an arbitrary MCP server key into a valid PersonAI plugin ID."""
    cleaned = re.sub(r"[^a-z0-9-]+", "-", str(raw_name or "").strip().lower()).strip("-")
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    if not cleaned or not cleaned[0].isalpha():
        cleaned = "mcp-" + (cleaned or "server")
    base = cleaned[:24].rstrip("-") or "mcp-server"
    candidate = base
    suffix = 2
    while candidate in used or not ID_RE.fullmatch(candidate):
        tail = f"-{suffix}"
        candidate = f"{base[:24 - len(tail)].rstrip('-')}{tail}"
        suffix += 1
    used.add(candidate)
    return candidate


def _extract_servers_mapping(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or not payload:
        raise PluginError("MCP 配置必须是 JSON 对象。")
    for wrapper in ("mcpServers", "servers"):
        if wrapper in payload:
            inner = payload[wrapper]
            if not isinstance(inner, dict) or not inner:
                raise PluginError(f"{wrapper} 必须是非空对象。")
            return inner
    # Allow pasting a single server mapping directly if all values are server dicts.
    if all(isinstance(v, dict) and ("command" in v or "url" in v or "serverUrl" in v) for v in payload.values()):
        return payload
    raise PluginError("未找到 mcpServers（或 servers）配置段。")


def _manifest_for_entry(raw_name: str, entry: Any, used_ids: set[str]) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise PluginError(f"MCP 服务「{raw_name}」的配置必须是对象。")
    plugin_id = normalize_server_id(raw_name, used_ids)
    display_name = str(entry.get("name") or raw_name).strip()[:80] or plugin_id
    description = str(entry.get("description") or "").strip()[:1000]

    url_value = entry.get("url") or entry.get("serverUrl")
    command_value = entry.get("command")

    if url_value and command_value:
        raise PluginError(f"MCP 服务「{raw_name}」不能同时指定 command 和 url。")

    if url_value:
        url = validate_http_url(str(url_value))
        raw_transport = str(entry.get("transport") or entry.get("type") or "streamable-http").strip().lower()
        if raw_transport in {"http", "streamable-http", "streamable_http", "streamablehttp"}:
            transport = "streamable-http"
        elif raw_transport == "sse":
            transport = "sse"
        else:
            raise PluginError(f"MCP 服务「{raw_name}」不支持传输类型 {raw_transport}（仅支持 streamable-http / sse）。")
        headers = entry.get("headers") or {}
        if not isinstance(headers, dict):
            raise PluginError(f"MCP 服务「{raw_name}」的 headers 必须是对象。")
        runtime: dict[str, Any] = {
            "kind": "http",
            "url": url,
            "transport": transport,
            "headers": {str(k): str(v) for k, v in headers.items()},
        }
        permissions = [f"通过 {transport} 访问远程 MCP 服务 {url}"]
        if not description:
            description = f"通过标准 MCP JSON 导入的远程服务（{transport}）。"
    elif command_value:
        command = str(command_value).strip()
        args_raw = entry.get("args") or []
        if not isinstance(args_raw, list):
            raise PluginError(f"MCP 服务「{raw_name}」的 args 必须是字符串数组。")
        env_raw = entry.get("env") or {}
        if not isinstance(env_raw, dict):
            raise PluginError(f"MCP 服务「{raw_name}」的 env 必须是对象。")
        keep_alive = entry.get("keepAlive", True)
        if type(keep_alive) is not bool:
            raise PluginError(f"MCP 服务「{raw_name}」的 keepAlive 必须是布尔值。")
        runtime = {
            "kind": "command-stdio",
            "command": command,
            "args": [str(a) for a in args_raw],
            "env": {str(k): str(v) for k, v in env_raw.items()},
            "keepAlive": keep_alive,
        }
        permissions = [f"运行本机命令 {command} 提供 MCP 工具（无系统沙箱）"]
        if not description:
            description = f"通过标准 MCP JSON 导入的命令型服务（{command}）。"
    else:
        raise PluginError(f"MCP 服务「{raw_name}」缺少 command 或 url。")

    manifest: dict[str, Any] = {
        "schemaVersion": 1,
        "id": plugin_id,
        "name": display_name,
        "version": "1.0.0",
        "description": description,
        "runtime": runtime,
        "permissions": permissions,
    }
    # Re-validate through the canonical manifest validator.
    return manifest_from({"plugin.json": json.dumps(manifest, ensure_ascii=False).encode("utf-8")})


def parse_mcp_servers_json(raw_text: str) -> list[dict[str, Any]]:
    """Parse standard ``mcpServers`` JSON text into validated PersonAI manifests."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise PluginError("请粘贴标准 mcpServers JSON 配置。")
    if len(raw_text.encode("utf-8")) > 64_000:
        raise PluginError("MCP 配置文本过大（上限 64 KB）。")
    try:
        payload = json.loads(raw_text)
    except ValueError as exc:
        raise PluginError("MCP 配置不是有效的 JSON。") from exc
    servers = _extract_servers_mapping(payload)
    if len(servers) > MAX_IMPORT_SERVERS:
        raise PluginError(f"单次最多导入 {MAX_IMPORT_SERVERS} 个 MCP 服务。")
    used_ids: set[str] = set()
    return [_manifest_for_entry(str(name), cfg, used_ids) for name, cfg in servers.items()]
