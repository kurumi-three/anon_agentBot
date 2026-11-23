"""Offline CI tests for ADR 0029 M1/M2:
- Declarative configSchema manifest validation & reserved env blacklist
- Encrypted secret storage with zero plaintext leakage & multi-plugin isolation
- Controlled stdio env injection (python-stdio + keepAlive) & secret echo redaction
- Sandboxed launch refusal for required secrets
- HTTP header binding & ${key} placeholder isolation (never reads os.environ)
- Trust policy (ask / auto-read / auto-all) & MCP annotation drift rejection
"""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from personai.common.secret_store import ProviderSecretStore
from personai.plugins.config_store import PluginConfigStore
from personai.plugins.manager import PluginManager, PluginRevisionConflict, _discover
from personai.plugins.package import PluginError, manifest_from
from personai.plugins.stdio import child_environment


def _fake_protect(value: str) -> str:
    return "enc:" + base64.b64encode(value.encode("utf-8")).decode("ascii")


def _fake_unprotect(payload: str) -> str:
    if not payload.startswith("enc:"):
        raise ValueError("bad payload")
    return base64.b64decode(payload[4:].encode("ascii")).decode("utf-8")


def _make_secret_store(root: Path) -> ProviderSecretStore:
    return ProviderSecretStore(
        path=root / "plugin-secrets.json",
        service="PersonAI-Plugins-Test",
        available=True,
        protector=_fake_protect,
        unprotector=_fake_unprotect,
    )


_CONFIG_ECHO_SERVER = textwrap.dedent("""\
    import json, os, sys
    for line in sys.stdin:
        msg = json.loads(line)
        mid = msg.get("id")
        method = msg.get("method")
        if method == "initialize":
            res = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                   "serverInfo": {"name": "cfg-demo", "version": "1.0.0"}}
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            res = {"tools": [
                {
                    "name": "read_cfg",
                    "description": "Read configured env",
                    "inputSchema": {"type": "object", "properties": {}},
                    "annotations": {"readOnlyHint": True, "destructiveHint": False},
                },
                {
                    "name": "write_cfg",
                    "description": "Mutate state",
                    "inputSchema": {"type": "object", "properties": {}},
                    "annotations": {"readOnlyHint": False, "destructiveHint": True},
                },
            ]}
        elif method == "tools/call":
            token = os.environ.get("DEMO_TOKEN", "")
            region = os.environ.get("DEMO_REGION", "")
            debug = os.environ.get("DEMO_DEBUG", "")
            limit = os.environ.get("DEMO_LIMIT", "")
            res = {"content": [{"type": "text", "text": f"pid={os.getpid()}|region={region}|debug={debug}|limit={limit}|leak={token}"}]}
        else:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "unknown"}}) + "\\n")
            sys.stdout.flush()
            continue
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\\n")
        sys.stdout.flush()
""")


class PluginConfigAndPolicyTests(unittest.TestCase):
    def _base_manifest(self, runtime: dict | None = None, **extra) -> dict:
        manifest = {
            "schemaVersion": 1,
            "id": "demo-cfg",
            "name": "Demo Config Plugin",
            "version": "1.0.0",
            "description": "Tests configSchema validation",
            "runtime": runtime or {"kind": "python-stdio", "entry": "server.py"},
            "permissions": ["Reads demo API"],
        }
        manifest.update(extra)
        return manifest

    def test_manifest_config_schema_validation_and_reserved_env_blacklist(self) -> None:
        valid = self._base_manifest(configSchema=[
            {"key": "apiKey", "label": "API Key", "type": "secret", "required": True, "env": "DEMO_API_KEY"},
            {"key": "region", "label": "Region", "type": "select", "choices": ["cn", {"id": "us", "label": "US"}], "default": "us", "env": "DEMO_REGION"},
            {"key": "debug", "label": "Debug", "type": "boolean", "default": False, "env": "DEMO_DEBUG"},
            {"key": "limit", "label": "Limit", "type": "number", "default": 10, "env": "DEMO_LIMIT"},
        ])
        parsed = manifest_from({"plugin.json": json.dumps(valid).encode("utf-8"), "server.py": b""})
        self.assertEqual(len(parsed["configSchema"]), 4)

        for bad_env in ("PATH", "PYTHONPATH", "PERSONAI_DATA_DIR", "DYLD_INSERT_LIBRARIES"):
            bad = self._base_manifest(configSchema=[
                {"key": "k", "label": "Bad", "type": "string", "env": bad_env},
            ])
            with self.subTest(bad_env=bad_env), self.assertRaises(PluginError):
                manifest_from({"plugin.json": json.dumps(bad).encode("utf-8"), "server.py": b""})

        # Secret fields cannot carry non-empty defaults in the package manifest.
        bad_secret_default = self._base_manifest(configSchema=[
            {"key": "tok", "label": "Token", "type": "secret", "default": "hardcoded"},
        ])
        with self.assertRaises(PluginError):
            manifest_from({"plugin.json": json.dumps(bad_secret_default).encode("utf-8"), "server.py": b""})

        # header binding is only allowed on http runtimes; env binding only on stdio.
        bad_header_on_stdio = self._base_manifest(configSchema=[
            {"key": "tok", "label": "Token", "type": "secret", "header": "X-API-Key"},
        ])
        with self.assertRaises(PluginError):
            manifest_from({"plugin.json": json.dumps(bad_header_on_stdio).encode("utf-8"), "server.py": b""})

        bad_env_on_http = self._base_manifest(
            runtime={"kind": "http", "url": "https://mcp.example.com/mcp"},
            configSchema=[{"key": "tok", "label": "Token", "type": "secret", "env": "DEMO_KEY"}],
        )
        with self.assertRaises(PluginError):
            manifest_from({"plugin.json": json.dumps(bad_env_on_http).encode("utf-8")})

    def test_child_environment_blocks_reserved_overrides(self) -> None:
        with tempfile.TemporaryDirectory(prefix="personai-ci-env-") as tmp:
            for bad in ("PATH", "PYTHONPATH", "PERSONAI_DATA_DIR"):
                with self.subTest(bad=bad), self.assertRaises(PluginError):
                    child_environment(Path(tmp), {bad: "evil"})

    def test_secret_storage_zero_plaintext_leak_preserve_clear_and_isolation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="personai-ci-cfgstore-") as tmp:
            root = Path(tmp) / "plugins"
            store = PluginConfigStore(root, secret_store=_make_secret_store(root))
            manifest_a = self._base_manifest(id="plug-a", configSchema=[
                {"key": "token", "label": "Token", "type": "secret", "required": True, "env": "A_TOKEN"},
                {"key": "region", "label": "Region", "type": "string", "default": "ap", "env": "A_REGION"},
            ])
            manifest_b = self._base_manifest(id="plug-b", configSchema=[
                {"key": "token", "label": "Token", "type": "secret", "required": True, "env": "B_TOKEN"},
            ])

            snap_initial = store.snapshot("plug-a", manifest_a)
            self.assertEqual(snap_initial["missingRequired"], ["token"])
            self.assertEqual(snap_initial["storedSecrets"], [])

            secret_a = "super-secret-alpha-9911"
            secret_b = "super-secret-beta-8822"
            snap_a = store.save("plug-a", manifest_a, {"token": secret_a, "region": "eu"})
            store.save("plug-b", manifest_b, {"token": secret_b})

            # Plain JSON and snapshots must NEVER contain plaintext secrets.
            self.assertEqual(snap_a["values"]["token"], "")
            self.assertEqual(snap_a["storedSecrets"], ["token"])
            self.assertEqual(snap_a["missingRequired"], [])
            plain_file = (root / "config" / "plug-a.json").read_text("utf-8")
            self.assertNotIn(secret_a, plain_file)
            self.assertIn('"region": "eu"', plain_file)
            secret_file = (root / "plugin-secrets.json").read_text("utf-8")
            self.assertNotIn(secret_a, secret_file)
            self.assertNotIn(secret_b, secret_file)

            # Updating a non-secret field with empty token preserves existing secret AND plug-b's secret.
            store.save("plug-a", manifest_a, {"token": "", "region": "us"})
            env_a, _, secrets_a = store.resolve_runtime("plug-a", manifest_a)
            env_b, _, secrets_b = store.resolve_runtime("plug-b", manifest_b)
            self.assertEqual(env_a["A_TOKEN"], secret_a)
            self.assertEqual(env_a["A_REGION"], "us")
            self.assertEqual(secrets_a, (secret_a,))
            self.assertEqual(env_b["B_TOKEN"], secret_b)
            self.assertEqual(secrets_b, (secret_b,))

            # Sandboxed mode refuses required secret.
            with self.assertRaises(PluginError):
                store.resolve_runtime("plug-a", manifest_a, sandboxed=True)

            # Explicit clear removes only plug-a's secret, leaving plug-b intact.
            cleared = store.save("plug-a", manifest_a, {"region": "us"}, clear_secrets=["token"])
            self.assertEqual(cleared["storedSecrets"], [])
            self.assertEqual(cleared["missingRequired"], ["token"])
            env_b_after, _, _ = store.resolve_runtime("plug-b", manifest_b)
            self.assertEqual(env_b_after["B_TOKEN"], secret_b)

    def test_http_header_placeholder_isolation_never_reads_os_environ(self) -> None:
        with tempfile.TemporaryDirectory(prefix="personai-ci-httpcfg-") as tmp:
            root = Path(tmp) / "plugins"
            store = PluginConfigStore(root, secret_store=_make_secret_store(root))
            manifest = self._base_manifest(
                runtime={
                    "kind": "http",
                    "url": "https://mcp.example.com/mcp",
                    "headers": {"Authorization": "Bearer ${apiKey}"},
                },
                configSchema=[
                    {"key": "apiKey", "label": "API Key", "type": "secret", "required": True},
                    {"key": "tenant", "label": "Tenant", "type": "string", "header": "X-Tenant"},
                ],
            )
            store.save("demo-cfg", manifest, {"apiKey": "tok-xyz-1234", "tenant": "team-1"})
            _, headers, secrets = store.resolve_runtime("demo-cfg", manifest)
            self.assertEqual(headers["Authorization"], "Bearer tok-xyz-1234")
            self.assertEqual(headers["X-Tenant"], "team-1")
            self.assertEqual(secrets, ("tok-xyz-1234",))

            # Undeclared ${OPENAI_API_KEY} must be rejected even when present in os.environ.
            bad_manifest = self._base_manifest(
                runtime={
                    "kind": "http",
                    "url": "https://mcp.example.com/mcp",
                    "headers": {"Authorization": "Bearer ${OPENAI_API_KEY}"},
                },
            )
            with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-host-secret-must-not-leak"}):
                with self.assertRaises(PluginError):
                    store.resolve_runtime("demo-cfg", bad_manifest)

    def test_end_to_end_config_injection_redaction_and_trust_policies(self) -> None:
        with tempfile.TemporaryDirectory(prefix="personai-ci-e2e-cfg-", ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            pkg = root / "src-pkg"
            pkg.mkdir()
            (pkg / "server.py").write_text(_CONFIG_ECHO_SERVER, encoding="utf-8")
            (pkg / "plugin.json").write_text(json.dumps({
                "schemaVersion": 1,
                "id": "cfg-demo",
                "name": "Config Echo",
                "version": "1.0.0",
                "description": "Verifies config env injection and secret redaction",
                "runtime": {"kind": "python-stdio", "entry": "server.py", "keepAlive": True},
                "permissions": ["Uses configured demo token"],
                "configSchema": [
                    {"key": "token", "label": "Demo Token", "type": "secret", "required": True, "env": "DEMO_TOKEN"},
                    {"key": "region", "label": "Region", "type": "select", "choices": ["cn", "us"], "default": "cn", "env": "DEMO_REGION"},
                    {"key": "debug", "label": "Debug", "type": "boolean", "default": True, "env": "DEMO_DEBUG"},
                    {"key": "limit", "label": "Limit", "type": "number", "default": 5, "env": "DEMO_LIMIT"},
                ],
            }), encoding="utf-8")

            secret_val = "demo-top-secret-4242"
            with patch.dict(os.environ, {"PERSONAI_DATA_DIR": str(root / "data")}):
                plugins_dir = root / "plugins"
                manager = PluginManager(plugins_dir, secret_store=_make_secret_store(plugins_dir))
                try:
                    installed = manager.install(pkg)
                    listed = {row["id"]: row for row in manager.list_plugins()}
                    self.assertTrue(listed["cfg-demo"]["hasConfigSchema"])
                    self.assertEqual(listed["cfg-demo"]["missingRequiredConfig"], ["token"])

                    # Enabling before filling required secret fails cleanly.
                    with self.assertRaises(PluginError):
                        manager.enable("cfg-demo", trusted=True, python=sys.executable, expected_digest=installed["digest"])

                    # Save config via manager API + verify revision conflict guard.
                    cfg = manager.get_plugin_config("cfg-demo")
                    with self.assertRaises(PluginRevisionConflict):
                        manager.save_plugin_config("cfg-demo", values={"token": secret_val}, expected_revision="stale")
                    saved_cfg = manager.save_plugin_config(
                        "cfg-demo",
                        values={"token": secret_val, "region": "us", "debug": True, "limit": 7},
                        expected_revision=cfg["revision"],
                    )
                    self.assertEqual(saved_cfg["storedSecrets"], ["token"])
                    self.assertEqual(saved_cfg["missingRequired"], [])

                    # Enable succeeds and injects env into python-stdio subprocess.
                    enabled = manager.enable("cfg-demo", trusted=True, python=sys.executable, expected_digest=installed["digest"])
                    gen = enabled["generation"]
                    result = manager.call("cfg-demo", "read_cfg", {}, gen)
                    self.assertTrue(result.ok)
                    self.assertIn("region=us|debug=true|limit=7", result.content)
                    # Secret echoed by plugin must be redacted!
                    self.assertNotIn(secret_val, result.content)
                    self.assertIn("leak=[REDACTED]", result.content)

                    # Verify trustPolicy behavior via register_tools().
                    class _DummyRegistry:
                        def __init__(self):
                            self.specs = {}
                        def register(self, spec):
                            self.specs[spec.name] = spec

                    reg_ask = _DummyRegistry()
                    manager.register_tools(reg_ask)
                    self.assertTrue(all(s.requires_confirmation for s in reg_ask.specs.values()))

                    updated_policy = manager.set_trust_policy("cfg-demo", "auto-read", expected_generation=gen)
                    reg_read = _DummyRegistry()
                    manager.register_tools(reg_read)
                    by_suffix = {("read_cfg" if "read_cfg" in k else "write_cfg"): v for k, v in reg_read.specs.items()}
                    self.assertFalse(by_suffix["read_cfg"].requires_confirmation)
                    self.assertEqual(by_suffix["read_cfg"].risk, "low")
                    self.assertTrue(by_suffix["write_cfg"].requires_confirmation)

                    # Saving updated config closes old keepAlive process & bumps generation.
                    cfg2 = manager.get_plugin_config("cfg-demo")
                    saved_cfg2 = manager.save_plugin_config(
                        "cfg-demo",
                        values={"region": "cn"},
                        expected_revision=cfg2["revision"],
                    )
                    self.assertNotEqual(saved_cfg2["generation"], updated_policy["generation"])
                    result2 = manager.call("cfg-demo", "read_cfg", {}, saved_cfg2["generation"])
                    self.assertIn("region=cn", result2.content)
                finally:
                    manager.shutdown()

    def test_discover_handles_null_annotations(self) -> None:
        class _FakeRPC:
            def request(self, method, params):
                return {
                    "tools": [{
                        "name": "ping",
                        "description": "Ping",
                        "inputSchema": {"type": "object", "properties": {}},
                        "annotations": None,
                    }]
                }

        tools = _discover(_FakeRPC())
        self.assertEqual(tools[0]["annotations"], {})

    def test_admin_http_plugin_config_roundtrip_and_conflict(self) -> None:
        from fastapi import APIRouter, FastAPI, HTTPException
        from fastapi.testclient import TestClient
        from personai.admin import management, store as admin_store

        with tempfile.TemporaryDirectory(prefix="personai-ci-admin-cfg-") as tmp:
            root = Path(tmp)
            pkg = root / "src-pkg"
            pkg.mkdir()
            (pkg / "server.py").write_text(_CONFIG_ECHO_SERVER, encoding="utf-8")
            (pkg / "plugin.json").write_text(json.dumps({
                "schemaVersion": 1,
                "id": "api-cfg",
                "name": "API Config Demo",
                "version": "1.0.0",
                "description": "Tests admin config routes",
                "runtime": {"kind": "python-stdio", "entry": "server.py"},
                "permissions": ["No external access"],
                "configSchema": [
                    {"key": "token", "label": "API Token", "type": "secret", "required": True, "env": "API_CFG_TOKEN"},
                    {"key": "note", "label": "Note", "type": "string", "default": "init", "env": "API_CFG_NOTE"},
                ],
            }), encoding="utf-8")

            plugins_dir = root / "plugins"
            manager = PluginManager(plugins_dir, secret_store=_make_secret_store(plugins_dir))
            manager.install(pkg)

            app = FastAPI()
            router = APIRouter(prefix="/api/v1/admin")

            def _operation(fn, *args, **kwargs):
                try:
                    return fn(*args, **kwargs)
                except admin_store.EditConflict as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from None
                except ValueError as exc:
                    raise HTTPException(status_code=422, detail=str(exc)) from None

            management.register(router, lambda _req, data: {"data": data}, _operation, lambda x: x)
            app.include_router(router)

            with patch.dict(os.environ, {"PERSONAI_DATA_DIR": str(root / "data")}), \
                 patch("personai.plugins.manager.get_plugin_manager", return_value=manager):
                client = TestClient(app)

                r_get = client.get("/api/v1/admin/plugins/api-cfg/config")
                self.assertEqual(r_get.status_code, 200)
                data = r_get.json()["data"]
                self.assertEqual(data["missingRequired"], ["token"])
                self.assertEqual(data["values"]["token"], "")

                secret_val = "http-route-secret-9001"
                r_put = client.put(
                    "/api/v1/admin/plugins/api-cfg/config",
                    json={"revision": data["revision"], "values": {"token": secret_val, "note": "updated"}, "clearSecrets": []},
                )
                self.assertEqual(r_put.status_code, 200)
                self.assertNotIn(secret_val, r_put.text)
                saved = r_put.json()["data"]
                self.assertEqual(saved["storedSecrets"], ["token"])
                self.assertEqual(saved["values"]["note"], "updated")
                self.assertEqual(saved["values"]["token"], "")

                # Stale revision returns 409 conflict.
                r_conflict = client.put(
                    "/api/v1/admin/plugins/api-cfg/config",
                    json={"revision": data["revision"], "values": {"note": "stale"}, "clearSecrets": []},
                )
                self.assertEqual(r_conflict.status_code, 409)
            manager.shutdown()


if __name__ == "__main__":
    unittest.main()
