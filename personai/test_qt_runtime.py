from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from personai.desktop.qt_runtime import configure_qt_environment


class QtRuntimeEnvironmentTests(unittest.TestCase):
    def test_explicit_windows_font_directory_is_set_before_qt_starts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fonts = Path(tmp) / "bundled-fonts"
            fonts.mkdir()
            env = {"PERSONAI_QT_FONT_DIR": str(fonts)}

            changed = configure_qt_environment(
                env,
                platform="win32",
            )

        self.assertEqual(env["QT_QPA_FONTDIR"], str(fonts))
        self.assertEqual(changed, {"QT_QPA_FONTDIR": str(fonts)})

    def test_existing_override_is_preserved(self) -> None:
        env = {"QT_QPA_FONTDIR": "custom"}
        configure_qt_environment(env, platform="win32")
        self.assertEqual(env["QT_QPA_FONTDIR"], "custom")

    def test_windows_system_font_directory_is_not_forced(self) -> None:
        env = {"WINDIR": "C:/Windows"}
        self.assertEqual(configure_qt_environment(env, platform="win32"), {})
        self.assertNotIn("QT_QPA_FONTDIR", env)

    def test_invalid_explicit_font_directory_is_ignored(self) -> None:
        env = {"PERSONAI_QT_FONT_DIR": "Z:/missing-fonts"}
        self.assertEqual(configure_qt_environment(env, platform="win32"), {})
        self.assertNotIn("QT_QPA_FONTDIR", env)

    def test_non_windows_does_not_set_windows_font_path(self) -> None:
        env: dict[str, str] = {}
        self.assertEqual(
            configure_qt_environment(env, platform="linux"),
            {},
        )
        self.assertNotIn("QT_QPA_FONTDIR", env)
