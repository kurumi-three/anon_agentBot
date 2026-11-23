"""Offline CI tests for ADR 0029 M3/M4:
- Plugin-embedded skills / SKILL.md validation & pack_loader lifecycle sync
- Upgrade review trigger when SKILL.md changes (anti-prompt-injection)
- Dev-link local folder loading, one-click reload (keepAlive refresh + new tools),
  and safe uninstall (never deletes workspace source directory)
- Built-in Creator Mode knowledge pack (examples/packs/plugin-creator)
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

from personai.plugins import pack_loader
from personai.plugins.manager import PluginManager
from personai.plugins.package import MAX_SKILL_BYTES, PluginError, manifest_from


def _make_server(reply_text: str, tool_name: str = "echo_v1") -> str:
    return textwrap.dedent(f"""\
        import json, os, sys
        for line in sys.stdin:
            msg = json.loads(line)
            mid = msg.get("id")
            method = msg.get("method")
            if method == "initialize":
                res = {{"protocolVersion": "2025-03-26", "capabilities": {{"tools": {{}}}},
                       "serverInfo": {{"name": "dev-demo", "version": "1.0.0"}}}}
            elif method == "notifications/initialized":
                continue
            elif method == "tools/list":
                res = {{"tools": [{{
                    "name": {tool_name!r},
                    "description": "Demo tool",
                    "inputSchema": {{"type": "object", "properties": {{}}}},
                    "annotations": {{"readOnlyHint": True, "destructiveHint": False}},
                }}]}}
            elif method == "tools/call":
                res = {{"content": [{{"type": "text", "text": f"{{os.getpid()}}:{reply_text}"}}]}}
            else:
                sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": mid, "error": {{"code": -32601, "message": "unknown"}}}}) + "\\n")
                sys.stdout.flush()
                continue
            sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": mid, "result": res}}) + "\\n")
            sys.stdout.flush()
    """)


class PluginSkillsAndDevTests(unittest.TestCase):
    def _base_manifest(self, **extra) -> dict:
        m = {
            "schemaVersion": 1,
            "id": "skill-demo",
            "name": "Skill Demo",
            "version": "1.0.0",
            "description": "Demo plugin with embedded skill",
            "runtime": {"kind": "python-stdio", "entry": "server.py", "keepAlive": True},
            "permissions": ["No external access"],
        }
        m.update(extra)
        return m

    def test_skills_manifest_validation_rules(self) -> None:
        m = self._base_manifest(skills={"keywords": ["weather", "天气"], "files": ["skills/guide.md"]})
        files = {
            "plugin.json": json.dumps(m).encode("utf-8"),
            "server.py": b"",
            "skills/guide.md": "# 天气查询步骤\n先调工具。".encode("utf-8"),
        }
        parsed = manifest_from(files)
        self.assertEqual(parsed["skills"]["files"], ["skills/guide.md"])

        # Reject missing declared file, non-.md file, >4 files, >32KB file.
        with self.assertRaises(PluginError):
            manifest_from({"plugin.json": files["plugin.json"], "server.py": b""})

        bad_ext = self._base_manifest(skills={"files": ["notes.txt"]})
        with self.assertRaises(PluginError):
            manifest_from({"plugin.json": json.dumps(bad_ext).encode("utf-8"), "server.py": b"", "notes.txt": b"hi"})

        too_many = self._base_manifest(skills={"files": [f"s{i}.md" for i in range(5)]})
        with self.assertRaises(PluginError):
            manifest_from({"plugin.json": json.dumps(too_many).encode("utf-8"), "server.py": b"", **{f"s{i}.md": b"x" for i in range(5)}})

        too_big = self._base_manifest()
        with self.assertRaises(PluginError):
            manifest_from({"plugin.json": json.dumps(too_big).encode("utf-8"), "server.py": b"", "SKILL.md": b"a" * (MAX_SKILL_BYTES + 1)})

    def test_embedded_skill_lifecycle_sync_and_upgrade_diff(self) -> None:
        with tempfile.TemporaryDirectory(prefix="personai-ci-skill-sync-") as tmp:
            root = Path(tmp)
            v1_dir = root / "v1"
            v1_dir.mkdir()
            (v1_dir / "server.py").write_text(_make_server("v1-ok"), encoding="utf-8")
            (v1_dir / "SKILL.md").write_text("# 天气助手指南\n查询天气请先调用 echo_v1。", encoding="utf-8")
            (v1_dir / "plugin.json").write_text(json.dumps(self._base_manifest(
                skills={"keywords": ["预报", "forecast"], "files": ["SKILL.md"]},
            )), encoding="utf-8")

            empty_packs = root / "packs"
            empty_packs.mkdir()

            with patch.dict(os.environ, {"PERSONAI_DATA_DIR": str(root / "data")}):
                manager = PluginManager(root / "plugins")
                try:
                    installed = manager.install(v1_dir)
                    # Disabled plugin skill MUST NOT be injected.
                    self.assertEqual(pack_loader.load_plugin_packs(manager), [])
                    self.assertEqual(
                        pack_loader.build_relevant_pack_prompt("帮我查一下明天预报", base_dir=empty_packs, plugin_manager=manager),
                        "",
                    )

                    enabled = manager.enable("skill-demo", trusted=True, python=sys.executable, expected_digest=installed["digest"])
                    listed = {row["id"]: row for row in manager.list_plugins()}
                    self.assertEqual(listed["skill-demo"]["skillCount"], 1)
                    self.assertEqual(listed["skill-demo"]["skillFiles"], ["SKILL.md"])

                    # Enabled plugin skill IS injected when keywords match.
                    prompt = pack_loader.build_relevant_pack_prompt("帮我查一下明天预报", base_dir=empty_packs, plugin_manager=manager)
                    self.assertIn("Skill Demo（插件技能）", prompt)
                    self.assertIn("查询天气请先调用 echo_v1", prompt)

                    # Upgrade that modifies SKILL.md MUST flag skillsChanged & require confirmation.
                    v2_dir = root / "v2"
                    v2_dir.mkdir()
                    (v2_dir / "server.py").write_text(_make_server("v1-ok"), encoding="utf-8")
                    (v2_dir / "SKILL.md").write_text("# 天气助手指南 v2\n已修改提示词。", encoding="utf-8")
                    (v2_dir / "plugin.json").write_text(json.dumps(self._base_manifest(
                        version="2.0.0",
                        skills={"keywords": ["预报", "forecast"], "files": ["SKILL.md"]},
                    )), encoding="utf-8")

                    upgraded = manager.upgrade("skill-demo", v2_dir, expected_generation=enabled["generation"])
                    self.assertTrue(upgraded["changes"]["skillsChanged"])
                    self.assertTrue(upgraded["requiresConfirmation"])
                    self.assertFalse(upgraded["enabled"])

                    # Because upgrade dropped to disabled, Skill immediately stops injecting.
                    self.assertEqual(pack_loader.load_plugin_packs(manager), [])
                finally:
                    manager.shutdown()

    def test_dev_link_reload_and_safe_uninstall(self) -> None:
        with tempfile.TemporaryDirectory(prefix="personai-ci-dev-link-") as tmp:
            root = Path(tmp)
            workspace_plugin = root / "workspace-my-plugin"
            workspace_plugin.mkdir()
            (workspace_plugin / "server.py").write_text(_make_server("hello-v1", "greet_v1"), encoding="utf-8")
            (workspace_plugin / "SKILL.md").write_text("# 本地开发插件\n使用 greet_v1。", encoding="utf-8")
            (workspace_plugin / "plugin.json").write_text(json.dumps(self._base_manifest(
                id="dev-local", name="Dev Local",
            )), encoding="utf-8")

            with patch.dict(os.environ, {"PERSONAI_DATA_DIR": str(root / "data")}):
                manager = PluginManager(root / "plugins")
                try:
                    linked = manager.link_dev(workspace_plugin)
                    self.assertTrue(linked["devLink"])
                    self.assertEqual(linked["devPath"], str(workspace_plugin.absolute()))
                    self.assertFalse((root / "plugins" / "packages" / "dev-local").exists())

                    enabled = manager.enable("dev-local", trusted=True, python=sys.executable, expected_digest=linked["digest"])
                    first = manager.call("dev-local", "greet_v1", {}, enabled["generation"])
                    self.assertTrue(first.ok)
                    pid1, body1 = first.content.split(":", 1)
                    self.assertEqual(body1, "hello-v1")

                    # Market upgrade refuses dev-linked plugins.
                    with self.assertRaises(PluginError):
                        manager.upgrade("dev-local", workspace_plugin, expected_generation=enabled["generation"])

                    # Edit workspace source live -> stale call rejected until reload.
                    (workspace_plugin / "server.py").write_text(_make_server("hello-v2", "greet_v2"), encoding="utf-8")
                    with self.assertRaises(PluginError):
                        manager.call("dev-local", "greet_v1", {}, enabled["generation"])

                    # One-click reload refreshes digest, drops old keepAlive process, discovers greet_v2.
                    reloaded = manager.reload_dev("dev-local")
                    self.assertTrue(reloaded["enabled"])
                    self.assertEqual([t["name"] for t in reloaded["tools"]], ["greet_v2"])
                    second = manager.call("dev-local", "greet_v2", {}, reloaded["generation"])
                    self.assertTrue(second.ok)
                    pid2, body2 = second.content.split(":", 1)
                    self.assertEqual(body2, "hello-v2")
                    self.assertNotEqual(pid1, pid2)

                    # Disable & uninstall MUST NEVER delete the user's workspace source directory!
                    manager.disable("dev-local")
                    manager.uninstall("dev-local")
                    self.assertTrue(workspace_plugin.is_dir())
                    self.assertTrue((workspace_plugin / "server.py").is_file())
                    self.assertEqual(manager.list_plugins(), [])
                finally:
                    manager.shutdown()

    def test_builtin_creator_mode_pack_loads_and_matches(self) -> None:
        examples_packs = Path(__file__).resolve().parents[2] / "examples" / "packs"
        packs = pack_loader.load_packs(examples_packs)
        by_id = {p.id: p for p in packs}
        self.assertIn("plugin-creator", by_id)
        creator = by_id["plugin-creator"]
        self.assertTrue(creator.enabled)
        self.assertGreaterEqual(len(creator.knowledge), 1)
        self.assertGreaterEqual(len(creator.skills), 1)
        prompt = pack_loader.build_relevant_pack_prompt("帮我写一个本地 MCP 插件", base_dir=examples_packs)
        self.assertIn("插件创作助手", prompt)
        self.assertIn("开发模式链接", prompt)


if __name__ == "__main__":
    unittest.main()
