"""Unit tests for selected-only Live2D asset serving and `/pet/` surface security."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from personai.desktop import live2d_library


def _create_fake_model(library: Path, folder: str, filename: str = "demo.model3.json") -> Path:
    model_dir = library / folder
    (model_dir / "textures").mkdir(parents=True, exist_ok=True)
    (model_dir / "demo.moc3").write_bytes(b"MOC3FAKE")
    (model_dir / "textures" / "tex_00.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (model_dir / "unreferenced_secret.json").write_text('{"secret":"nope"}', encoding="utf-8")
    (model_dir / "evil.py").write_text("print(1)\n", encoding="utf-8")
    model_json = {
        "Version": 3,
        "FileReferences": {
            "Moc": "demo.moc3",
            "Textures": ["textures/tex_00.png"],
        },
    }
    model_path = model_dir / filename
    model_path.write_text(json.dumps(model_json), encoding="utf-8")
    return model_path


class Live2DPetAssetBoundaryTests(unittest.TestCase):
    def test_descriptor_and_asset_whitelist_enforce_selected_model_only(self) -> None:
        with tempfile.TemporaryDirectory(prefix="personai-ci-live2d-") as tmp:
            data_dir = Path(tmp).resolve() / "data"
            data_dir.mkdir()
            library = data_dir / "live2d-models"
            _create_fake_model(library, "悠小喵 demo", "miao.model3.json")
            _create_fake_model(library, "other_pet", "other.model3.json")

            with patch.dict(os.environ, {"PERSONAI_DATA_DIR": str(data_dir)}):
                # 1. Nothing selected yet
                empty = live2d_library.active_model_descriptor()
                self.assertFalse(empty["renderable"])
                self.assertIsNone(empty["entryUrl"])

                # 2. Select model with CJK + trailing space folder name
                snap = live2d_library.snapshot()
                miao = next(item for item in snap["items"] if "miao.model3.json" in item["id"])
                live2d_library.select(miao["id"])

                active = live2d_library.active_model_descriptor()
                self.assertTrue(active["renderable"])
                self.assertEqual(active["modelFile"], "miao.model3.json")
                asset_key = active["assetKey"]
                self.assertTrue(asset_key and asset_key.isascii())
                self.assertIn(f"/api/v1/admin/appearance/live2d/assets/{asset_key}/", active["entryUrl"])

                # 3. Entry model3.json and referenced textures/moc are allowed
                resolved_entry = live2d_library.resolve_selected_model_file(asset_key, "miao.model3.json")
                self.assertEqual(resolved_entry.name, "miao.model3.json")
                resolved_tex = live2d_library.resolve_selected_model_file(asset_key, "textures/tex_00.png")
                self.assertEqual(resolved_tex.name, "tex_00.png")

                # 4. Non-referenced files, forbidden extensions, path traversal, and wrong keys are blocked
                with self.assertRaises(PermissionError):
                    live2d_library.resolve_selected_model_file(asset_key, "unreferenced_secret.json")
                with self.assertRaises(PermissionError):
                    live2d_library.resolve_selected_model_file(asset_key, "evil.py")
                with self.assertRaises(PermissionError):
                    live2d_library.resolve_selected_model_file(asset_key, "../other_pet/other.model3.json")
                with self.assertRaises(PermissionError):
                    live2d_library.resolve_selected_model_file("wrong-key", "miao.model3.json")

                # 5. Disabling Live2D render blocks serving assets immediately
                live2d_library.set_render_enabled(False)
                disabled = live2d_library.active_model_descriptor()
                self.assertFalse(disabled["renderable"])
                self.assertEqual(disabled["status"], "disabled")
                with self.assertRaises(PermissionError):
                    live2d_library.resolve_selected_model_file(asset_key, "miao.model3.json")

                # 6. Clearing selection invalidates assets cleanly
                live2d_library.set_render_enabled(True)
                live2d_library.clear()
                cleared = live2d_library.active_model_descriptor()
                self.assertFalse(cleared["renderable"])
                with self.assertRaises(FileNotFoundError):
                    live2d_library.resolve_selected_model_file(asset_key, "miao.model3.json")

    def test_fullscreen_probe_returns_bool_and_handles_non_win32(self) -> None:
        from personai.platform_adapter import desktop as desktop_adapter

        result = desktop_adapter.is_foreground_fullscreen(ignore_pids={os.getpid()})
        self.assertIsInstance(result, bool)
        with patch("sys.platform", "linux"):
            self.assertFalse(desktop_adapter.is_foreground_fullscreen())


if __name__ == "__main__":
    unittest.main()
