"""Unit & offline integration tests for upgraded MCP support:
- Standard mcpServers JSON import
- Persistent stdio keep-alive session reuse & teardown
- Remote Streamable HTTP (JSON & SSE) transport + URL security checks
- Extended MCP tool content extraction (text, resource, image placeholder)
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

import httpx

from personai.plugins.http_client import MCPHttpClient
from personai.plugins.manager import PluginManager, _discover, _extract_content_text
from personai.plugins.mcp_import import parse_mcp_servers_json
from personai.plugins.package import PluginError, validate_http_url


_STATEFUL_MCP_SERVER = textwrap.dedent("""\
    import json, os, sys
    count = 0
    for line in sys.stdin:
        msg = json.loads(line)
        mid = msg.get("id")
        method = msg.get("method")
        if method == "initialize":
            res = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                   "serverInfo": {"name": "stateful-demo", "version": "1.0.0"}}
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            res = {"tools": [{
                "name": "ping_counter",
                "description": "Return process pid and call count",
                "inputSchema": {"type": "object", "properties": {}},
            }]}
        elif method == "tools/call":
            count += 1
            res = {"content": [{"type": "text", "text": f"{os.getpid()}:{count}"}]}
        else:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "unknown"}}) + "\\n")
            sys.stdout.flush()
            continue
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\\n")
        sys.stdout.flush()
""")


class McpUpgradeTests(unittest.TestCase):
    def test_parse_standard_mcp_servers_json(self) -> None:
        raw = json.dumps({
            "mcpServers": {
                "Memory Server!": {
                    "command": "npx",
                    "args": ["-y", "@modelcontextprotocol/server-memory"],
                    "env": {"NODE_ENV": "production"},
                },
                "Remote Docs": {
                    "url": "https://mcp.example.com/mcp",
                    "headers": {"Authorization": "Bearer demo-token"},
                },
                "Local SSE": {
                    "url": "http://127.0.0.1:8080/sse",
                    "type": "sse",
                },
            }
        })
        manifests = parse_mcp_servers_json(raw)
        self.assertEqual(len(manifests), 3)

        by_id = {m["id"]: m for m in manifests}
        self.assertIn("memory-server", by_id)
        self.assertEqual(by_id["memory-server"]["runtime"]["kind"], "command-stdio")
        self.assertTrue(by_id["memory-server"]["runtime"]["keepAlive"])

        self.assertIn("remote-docs", by_id)
        self.assertEqual(by_id["remote-docs"]["runtime"]["kind"], "http")
        self.assertEqual(by_id["remote-docs"]["runtime"]["transport"], "streamable-http")
        self.assertEqual(by_id["remote-docs"]["runtime"]["headers"]["Authorization"], "Bearer demo-token")

        self.assertIn("local-sse", by_id)
        self.assertEqual(by_id["local-sse"]["runtime"]["transport"], "sse")

    def test_validate_http_url_blocks_non_loopback_http_and_embedded_credentials(self) -> None:
        self.assertEqual(validate_http_url("https://mcp.example.com/v1"), "https://mcp.example.com/v1")
        self.assertEqual(validate_http_url("http://127.0.0.1:9000/mcp"), "http://127.0.0.1:9000/mcp")
        self.assertEqual(validate_http_url("http://localhost:3000/sse"), "http://localhost:3000/sse")

        with self.assertRaises(PluginError):
            validate_http_url("http://mcp.example.com/mcp")
        with self.assertRaises(PluginError):
            validate_http_url("https://user:pass@mcp.example.com/mcp")
        with self.assertRaises(PluginError):
            validate_http_url("file:///etc/passwd")

    def test_install_mcp_servers_creates_disabled_records_and_rejects_duplicates(self) -> None:
        with tempfile.TemporaryDirectory(prefix="personai-ci-mcp-import-") as tmp:
            manager = PluginManager(Path(tmp) / "plugins")
            try:
                raw = json.dumps({
                    "mcpServers": {
                        "docs": {"url": "https://mcp.example.com/mcp"},
                    }
                })
                installed = manager.install_mcp_servers(raw)
                self.assertEqual(len(installed), 1)
                self.assertEqual(installed[0]["id"], "docs")
                self.assertFalse(installed[0]["enabled"])
                self.assertEqual(installed[0]["manifest"]["runtime"]["kind"], "http")

                with self.assertRaises(PluginError):
                    manager.install_mcp_servers(raw)
            finally:
                manager.shutdown()

    def test_keep_alive_stdio_session_reuses_same_process_and_closes_on_disable(self) -> None:
        with tempfile.TemporaryDirectory(prefix="personai-ci-mcp-pool-") as tmp:
            root = Path(tmp)
            pkg = root / "src-pkg"
            pkg.mkdir()
            (pkg / "server.py").write_text(_STATEFUL_MCP_SERVER, encoding="utf-8")
            (pkg / "plugin.json").write_text(json.dumps({
                "schemaVersion": 1,
                "id": "stateful-demo",
                "name": "Stateful Demo",
                "version": "1.0.0",
                "description": "Tests keepAlive process reuse",
                "runtime": {"kind": "python-stdio", "entry": "server.py", "keepAlive": True},
                "permissions": ["No external access"],
            }), encoding="utf-8")

            with patch.dict(os.environ, {"PERSONAI_DATA_DIR": str(root / "data")}):
                manager = PluginManager(root / "plugins")
                try:
                    installed = manager.install(pkg)
                    enabled = manager.enable(
                        installed["id"],
                        trusted=True,
                        python=sys.executable,
                        expected_digest=installed["digest"],
                    )
                    gen = enabled["generation"]
                    first = manager.call("stateful-demo", "ping_counter", {}, gen)
                    second = manager.call("stateful-demo", "ping_counter", {}, gen)

                    pid1, cnt1 = first.content.split(":")
                    pid2, cnt2 = second.content.split(":")
                    self.assertEqual(pid1, pid2)
                    self.assertEqual((cnt1, cnt2), ("1", "2"))

                    listed = {row["id"]: row for row in manager.list_plugins()}
                    self.assertTrue(listed["stateful-demo"]["connected"])

                    manager.disable("stateful-demo")
                    listed_after = {row["id"]: row for row in manager.list_plugins()}
                    self.assertFalse(listed_after["stateful-demo"]["connected"])
                finally:
                    manager.shutdown()

    def test_streamable_http_client_handles_json_sse_and_session_cleanup(self) -> None:
        seen_methods: list[str] = []
        seen_session_headers: list[str | None] = []
        deleted = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "DELETE":
                deleted.append(request.headers.get("mcp-session-id"))
                return httpx.Response(204)
            body = json.loads(request.content.decode("utf-8"))
            method = body["method"]
            seen_methods.append(method)
            seen_session_headers.append(request.headers.get("mcp-session-id"))
            if method == "initialize":
                return httpx.Response(
                    200,
                    headers={"Mcp-Session-Id": "sess-42", "Content-Type": "application/json"},
                    json={
                        "jsonrpc": "2.0",
                        "id": body["id"],
                        "result": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {"tools": {}},
                            "serverInfo": {"name": "remote", "version": "1.0.0"},
                        },
                    },
                )
            if method == "notifications/initialized":
                return httpx.Response(202)
            if method == "tools/list":
                # Return Streamable HTTP SSE payload to verify SSE parsing too.
                sse_payload = (
                    "event: message\n"
                    "data: " + json.dumps({
                        "jsonrpc": "2.0",
                        "id": body["id"],
                        "result": {
                            "tools": [{
                                "name": "lookup",
                                "description": "Remote lookup",
                                "inputSchema": {"type": "object", "properties": {}},
                            }]
                        },
                    }) + "\n\n"
                )
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/event-stream"},
                    content=sse_payload.encode("utf-8"),
                )
            return httpx.Response(400)

        transport = httpx.MockTransport(handler)
        client = MCPHttpClient(http_client_factory=lambda: httpx.Client(transport=transport))
        tools = client.run(
            "https://mcp.example.com/mcp",
            _discover,
            headers={"Authorization": "Bearer test"},
            timeout=10.0,
        )
        self.assertEqual([t["name"] for t in tools], ["lookup"])
        self.assertEqual(seen_methods, ["initialize", "notifications/initialized", "tools/list"])
        self.assertEqual(seen_session_headers, [None, "sess-42", "sess-42"])
        self.assertEqual(deleted, ["sess-42"])

    def test_extract_content_text_supports_text_resource_and_media_placeholders(self) -> None:
        text = _extract_content_text({
            "content": [
                {"type": "text", "text": "Summary"},
                {"type": "resource", "resource": {"uri": "doc://1", "text": "Inline body"}},
                {"type": "image", "mimeType": "image/png", "data": "AAAA"},
            ]
        })
        self.assertIn("Summary", text)
        self.assertIn("[resource doc://1]\nInline body", text)
        self.assertIn("[image 结果: image/png]", text)


if __name__ == "__main__":
    unittest.main()
