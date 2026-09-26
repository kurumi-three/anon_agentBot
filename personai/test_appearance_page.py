"""外观页：预设/明暗的可选、即改即存与信号。

需要 QApplication，所以按仓库约定单独跑：
    venv/Scripts/python.exe -m unittest personai.test_appearance_page
"""
from __future__ import annotations

import os
import tempfile
import unittest

from PySide6.QtWidgets import QApplication

from . import settings_ui
from . import theme_presets
from .appearance_page import AppearancePage

_app = QApplication.instance() or QApplication([])


class AppearancePageTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("PERSONAI_DATA_DIR")
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old
        self._tmp.cleanup()

    def test_builds_a_row_for_every_preset_and_mode(self) -> None:
        page = AppearancePage()
        self.assertEqual(len(page._preset_rows), len(theme_presets.THEME_PRESETS))
        self.assertEqual(len(page._mode_rows), len(theme_presets.THEME_MODES))

    def test_default_selection_is_reflected(self) -> None:
        page = AppearancePage()
        active = [k for k, row in page._preset_rows.items() if row._active]
        self.assertEqual(active, [theme_presets.DEFAULT_PRESET_ID])

    def test_picking_a_preset_persists_and_marks_it(self) -> None:
        page = AppearancePage()
        page._on_pick_preset("kolo")
        self.assertEqual(theme_presets.load_ui_theme()["presetId"], "kolo")
        active = [k for k, row in page._preset_rows.items() if row._active]
        self.assertEqual(active, ["kolo"])

    def test_picking_a_preset_keeps_current_mode(self) -> None:
        """换预设不应把明暗重置回默认——这是单键存两个值的意义。"""
        page = AppearancePage()
        page._on_pick_mode("Dark")
        page._on_pick_preset("matcha")
        theme = theme_presets.load_ui_theme()
        self.assertEqual(theme["presetId"], "matcha")
        self.assertEqual(theme["mode"], "Dark")

    def test_picking_a_mode_keeps_current_preset(self) -> None:
        page = AppearancePage()
        page._on_pick_preset("lilac")
        page._on_pick_mode("Light")
        theme = theme_presets.load_ui_theme()
        self.assertEqual(theme["presetId"], "lilac")
        self.assertEqual(theme["mode"], "Light")

    def test_changed_signal_carries_both_values(self) -> None:
        page = AppearancePage()
        seen: list[tuple[str, str]] = []
        page.changed.connect(lambda p, m: seen.append((p, m)))
        page._on_pick_preset("aqua")
        page._on_pick_mode("Dark")
        self.assertEqual(seen[-1], ("aqua", "Dark"))

    def test_unknown_preset_does_not_crash(self) -> None:
        page = AppearancePage()
        page._on_pick_preset("no-such-preset")
        self.assertIn(
            theme_presets.load_ui_theme()["presetId"], theme_presets.THEME_PRESETS
        )

    def test_palette_selection_follows_the_preset(self) -> None:
        """回归锁：选中态必须由预设主色派生，不能再是写死的蓝/青。"""
        theme_presets.save_ui_theme("kolo", "Light")
        colors = settings_ui.colors()
        # kolo 浅色主色 #EA5252 与它混白后的红系；写死的旧值里没有红色分量
        self.assertNotEqual(colors["selected"], "rgba(0,150,170,0.12)")
        self.assertNotEqual(colors["selected_border"], "rgba(0,150,170,0.35)")
        self.assertIn("brand", colors)

    def test_palette_exposes_the_derived_accent_keys(self) -> None:
        colors = settings_ui.colors()
        for key in (
            "brand",
            "accent",
            "accent_ink",
            "accent_fill",
            "accent_line",
            "accent_soft",
        ):
            self.assertIn(key, colors)
            self.assertTrue(str(colors[key]).startswith("#"), key)


if __name__ == "__main__":
    unittest.main()
