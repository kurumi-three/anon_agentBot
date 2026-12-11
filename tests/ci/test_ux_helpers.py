"""Unit tests for UX helpers: bounded @file index, redacted support bundle, and contextWindow metadata."""
from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from personai.admin import store as admin_store
from personai.admin.support_bundle import build_support_bundle
from personai.workspace.file_index import list_workspace_files


class WorkspaceFileIndexTests(unittest.TestCase):
    def test_lists_safe_files_ranks_matches_and_excludes_sensitive_and_hidden_paths(self) -> None:
        with tempfile.TemporaryDirectory(prefix="personai-ci-fileindex-") as tmp:
            base = Path(tmp).resolve()
            data_dir = base / "appdata"
            ws = base / "project"
            data_dir.mkdir()
            ws.mkdir()

            # Normal files
            (ws / "README.md").write_text("# Demo\n", encoding="utf-8")
            (ws / "src").mkdir()
            (ws / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
            (ws / "src" / "app_utils.py").write_text("pass\n", encoding="utf-8")
            (ws / "docs").mkdir()
            (ws / "docs" / "my_app_guide.md").write_text("guide\n", encoding="utf-8")

            # Must be excluded: hidden dirs, excluded dirs, .env files, sensitive credential files
            (ws / ".git").mkdir()
            (ws / ".git" / "config").write_text("[core]\n", encoding="utf-8")
            (ws / ".ssh").mkdir()
            (ws / ".ssh" / "id_ed25519").write_text("PRIVATE\n", encoding="utf-8")
            (ws / "node_modules").mkdir()
            (ws / "node_modules" / "pkg.js").write_text("module.exports={}\n", encoding="utf-8")
            (ws / ".env").write_text("SECRET=1\n", encoding="utf-8")
            (ws / ".env.local").write_text("SECRET=2\n", encoding="utf-8")
            (ws / "provider-secrets.json").write_text('{"key":"sk-123"}\n', encoding="utf-8")

            with patch.dict(os.environ, {"PERSONAI_DATA_DIR": str(data_dir)}):
                all_res = list_workspace_files(ws, "")
                self.assertTrue(all_res["ok"])
                paths = [item["path"] for item in all_res["files"]]
                self.assertIn("README.md", paths)
                self.assertIn("src/app.py", paths)
                self.assertIn("src/app_utils.py", paths)
                self.assertIn("docs/my_app_guide.md", paths)
                for forbidden in (
                    ".git/config",
                    ".ssh/id_ed25519",
                    "node_modules/pkg.js",
                    ".env",
                    ".env.local",
                    "provider-secrets.json",
                ):
                    self.assertNotIn(forbidden, paths)

                ranked = list_workspace_files(ws, "app")
                self.assertTrue(ranked["ok"])
                ranked_paths = [item["path"] for item in ranked["files"]]
                # Filename prefix matches ("app.py", "app_utils.py") outrank substring match ("my_app_guide.md")
                self.assertEqual(ranked_paths[0], "src/app.py")
                self.assertEqual(ranked_paths[1], "src/app_utils.py")
                self.assertEqual(ranked_paths[2], "docs/my_app_guide.md")

    def test_rejects_missing_or_app_data_workspace_root(self) -> None:
        with tempfile.TemporaryDirectory(prefix="personai-ci-fileindex-bad-") as tmp:
            data_dir = Path(tmp).resolve() / "appdata"
            data_dir.mkdir()
            with patch.dict(os.environ, {"PERSONAI_DATA_DIR": str(data_dir)}):
                missing = list_workspace_files(Path(tmp) / "does-not-exist")
                self.assertFalse(missing["ok"])
                self.assertEqual(missing["files"], [])

                inside = list_workspace_files(data_dir)
                self.assertFalse(inside["ok"])
                self.assertEqual(inside["files"], [])


class SupportBundleTests(unittest.TestCase):
    def test_support_bundle_redacts_secrets_and_excludes_private_databases(self) -> None:
        with tempfile.TemporaryDirectory(prefix="personai-ci-bundle-") as tmp:
            data_dir = Path(tmp).resolve() / "data"
            (data_dir / "logs").mkdir(parents=True)
            (data_dir / "memory").mkdir(parents=True)

            api_token = "tok_live_very_secret_admin_token_987654"
            sk_secret = "sk-proj-superSecretApiKeyValue1234567890"
            cookie_secret = "SESSDATA_SUPER_SECRET_COOKIE_9999999"
            pwd_secret = "MyTopSecretPassword!2026"

            (data_dir / "agent-api-token").write_text(api_token, encoding="utf-8")
            (data_dir / "provider-secrets.json").write_text(
                json.dumps({"p1": sk_secret}),
                encoding="utf-8",
            )
            (data_dir / "app-config.json").write_text(
                json.dumps(
                    {
                        "theme": "light",
                        "bilibili": {"cookie": cookie_secret, "enabled": True},
                        "smtp": {"password": pwd_secret, "host": "smtp.example.com"},
                        "apiKey": sk_secret,
                    }
                ),
                encoding="utf-8",
            )
            (data_dir / "logs" / "personai.common.log").write_text(
                f"01-01 12:00:00 ERROR Authorization: Bearer {api_token}\n"
                f"01-01 12:00:01 WARNING provider failed key={sk_secret}\n"
                "01-01 12:00:02 INFO normal startup line\n",
                encoding="utf-8",
            )
            # Private user files that MUST NOT be included in the ZIP
            (data_dir / "agent-sessions.db").write_bytes(b"SQLite private chats")
            (data_dir / "memory" / "MEMORY.md").write_text("private diary secret", encoding="utf-8")

            with patch.dict(os.environ, {"PERSONAI_DATA_DIR": str(data_dir)}):
                filename, payload = build_support_bundle()

            self.assertTrue(filename.startswith("personai-diagnostics-"))
            self.assertTrue(filename.endswith(".zip"))

            with zipfile.ZipFile(io.BytesIO(payload), "r") as zf:
                names = set(zf.namelist())
                self.assertIn("README.txt", names)
                self.assertIn("system.json", names)
                self.assertIn("diagnostics.json", names)
                self.assertIn("config-redacted.json", names)
                self.assertIn("logs/personai.common.log", names)
                self.assertNotIn("agent-sessions.db", names)
                self.assertFalse(any("MEMORY.md" in name or "sessions" in name for name in names))

                cfg = json.loads(zf.read("config-redacted.json").decode("utf-8"))
                self.assertEqual(cfg["theme"], "light")
                self.assertEqual(cfg["bilibili"]["cookie"], "[REDACTED]")
                self.assertEqual(cfg["smtp"]["password"], "[REDACTED]")
                self.assertEqual(cfg["apiKey"], "[REDACTED]")

                combined = "\n".join(zf.read(name).decode("utf-8", errors="replace") for name in names)
                for secret in (api_token, sk_secret, cookie_secret, pwd_secret, "private diary secret"):
                    self.assertNotIn(secret, combined)
                self.assertIn("normal startup line", combined)


class ChatModelsSnapshotTests(unittest.TestCase):
    def test_chat_models_snapshot_exposes_context_window(self) -> None:
        with tempfile.TemporaryDirectory(prefix="personai-ci-models-") as tmp:
            data_dir = Path(tmp).resolve() / "data"
            data_dir.mkdir()
            (data_dir / "model-providers.json").write_text(
                json.dumps(
                    [
                        {
                            "id": "ds-1",
                            "name": "DeepSeek",
                            "baseUrl": "https://api.deepseek.com/v1",
                            "model": "deepseek-chat",
                            "enabled": True,
                            "contextWindow": 128000,
                        },
                        {
                            "id": "local-1",
                            "name": "Ollama",
                            "baseUrl": "http://127.0.0.1:11434/v1",
                            "model": "qwen2.5:14b",
                            "enabled": True,
                            "detectedContextWindow": 32768,
                        },
                    ]
                ),
                encoding="utf-8",
            )
            (data_dir / "app-config.json").write_text(
                json.dumps({"selectedProviderId": "ds-1"}),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"PERSONAI_DATA_DIR": str(data_dir)}):
                snap = admin_store.chat_models_snapshot()

            self.assertIsNotNone(snap["current"])
            self.assertEqual(snap["current"]["id"], "ds-1")
            self.assertEqual(snap["current"]["contextWindow"], 128000)
            by_id = {c["id"]: c for c in snap["choices"]}
            self.assertEqual(by_id["local-1"]["contextWindow"], 32768)


if __name__ == "__main__":
    unittest.main()
