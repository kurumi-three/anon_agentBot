from __future__ import annotations

import tomllib
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


class PackagingContractTests(unittest.TestCase):
    def test_spec_packages_runtime_resources_and_uses_onedir(self) -> None:
        source = (ROOT / "packaging" / "personai.spec").read_text("utf-8")
        for marker in (
            "Path(SPECPATH).resolve().parent",
            '"ui" / "dist"',
            '"roles"',
            '"knowledge"',
            '".personai" / "packs"',
            '"PySide6.QtWebEngineWidgets"',
            "COLLECT(",
            'contents_directory="_internal"',
        ):
            self.assertIn(marker, source)
        self.assertNotIn("Path(SPECPATH).resolve().parent.parent", source)
        self.assertIn("PERSONAI_BUILD_FEATURES", source)
        self.assertIn("all_optional_packages - selected_packages", source)
        for feature in ("api", "qq", "web", "live2d", "speech", "vision", "automation"):
            self.assertIn(f'"{feature}":', source)
        self.assertNotIn('include_optional("qfluentwidgets")', source)

    def test_portable_builder_builds_frontend_and_writes_marker(self) -> None:
        source = (ROOT / "tools" / "build_portable.ps1").read_text("utf-8")
        self.assertIn("npm run build", source)
        self.assertIn("PyInstaller", source)
        self.assertIn("portable.flag", source)
        self.assertIn("Compress-Archive", source)
        self.assertIn("PERSONAI_BUILD_FEATURES", source)
        self.assertIn("[string[]]$Features", source)
        self.assertIn('Join-Path $Root "venv"', source)
        self.assertIn('Join-Path $Root "packaging"', source)
        self.assertIn('Join-Path $Root "dist"', source)
        self.assertNotIn("venvScriptspython.exe", source)
        self.assertNotIn("packagingpersonai.spec", source)
        self.assertNotIn("distPersonAI", source)

    def test_dependency_groups_exist(self) -> None:
        for name in (
            "requirements-core.txt",
            "requirements-api.txt",
            "requirements-qq.txt",
            "requirements-web.txt",
            "requirements-live2d.txt",
            "requirements-speech.txt",
            "requirements-vision.txt",
            "requirements-automation.txt",
            "requirements-build.txt",
        ):
            self.assertTrue((ROOT / name).is_file(), name)

    def test_pyproject_exports_all_optional_dependency_groups(self) -> None:
        config = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
        project = config["project"]
        self.assertIn("optional-dependencies", project["dynamic"])
        groups = config["tool"]["setuptools"]["dynamic"]["optional-dependencies"]
        self.assertEqual(
            set(groups),
            {
                "api", "qq", "web", "live2d", "speech", "vision",
                "automation", "security", "study",
            },
        )


if __name__ == "__main__":
    unittest.main()
