"""主题预设的读写、回退与色值派生。"""
from __future__ import annotations

import os
import tempfile
import unittest

from personai.desktop import theme_presets as tp


class ThemePresetsTest(unittest.TestCase):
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

    def test_round_trip(self) -> None:
        tp.save_ui_theme("kolo", "Dark")
        self.assertEqual(tp.load_ui_theme(), {"presetId": "kolo", "mode": "Dark"})

    def test_missing_file_falls_back_to_default(self) -> None:
        self.assertEqual(
            tp.load_ui_theme(),
            {"presetId": tp.DEFAULT_PRESET_ID, "mode": tp.DEFAULT_MODE},
        )

    def test_unknown_values_are_normalized_not_raised(self) -> None:
        """手改 JSON 写进垃圾值不应抛异常，应静默归一到默认。"""
        tp.save_ui_theme("不存在的预设", "purple")
        self.assertEqual(
            tp.load_ui_theme(),
            {"presetId": tp.DEFAULT_PRESET_ID, "mode": tp.DEFAULT_MODE},
        )

    def test_bare_string_preset_id_is_tolerated(self) -> None:
        """容错：uiTheme 只存了 presetId 字符串的简写形式。"""
        from .config import load_app_config
        from .settings_store import save_app_config

        cfg = load_app_config()
        cfg["uiTheme"] = "sakura"
        save_app_config(cfg)
        self.assertEqual(tp.load_ui_theme()["presetId"], "sakura")

    def test_resolve_colors_picks_matching_variant(self) -> None:
        light = tp.resolve_colors("kolo", False)
        dark = tp.resolve_colors("kolo", True)
        self.assertEqual(light["brand"], "#EA5252")
        self.assertEqual(dark["brand"], "#E05252")
        self.assertNotEqual(light["brand"], dark["brand"])

    def test_resolve_colors_unknown_preset_falls_back(self) -> None:
        got = tp.resolve_colors("nope", False)
        expected = tp.resolve_colors(tp.DEFAULT_PRESET_ID, False)
        self.assertEqual(got, expected)

    def test_snapshot_theme_shape(self) -> None:
        tp.save_ui_theme("matcha", "Light")
        snap = tp.snapshot_theme()
        self.assertEqual(snap["presetId"], "matcha")
        self.assertFalse(snap["dark"])
        self.assertEqual(snap["brand"], "#66BB6A")

    def test_snapshot_dark_mode_is_resolved_not_raw(self) -> None:
        """snapshot 下发的 dark 必须是解析后的布尔值，而不是 "Auto" 这种原值。"""
        tp.save_ui_theme("aqua", "Dark")
        snap = tp.snapshot_theme()
        self.assertIs(snap["dark"], True)
        self.assertEqual(snap["brand"], "#4A89DC")

    def test_snapshot_carries_derived_brand_shades(self) -> None:
        """品牌派生色由 Python 算好下发，React 不再自己实现一套 blend。"""
        tp.save_ui_theme("kolo", "Light")
        snap = tp.snapshot_theme()
        for key in ("brandInk", "brandFill", "brandLine"):
            self.assertIn(key, snap)
            self.assertTrue(str(snap[key]).startswith("#"), key)

    def test_derived_shades_differ_between_light_and_dark(self) -> None:
        """同一预设的填充/描边在深浅色下必须不同——否则深色下发灰。"""
        tp.save_ui_theme("kolo", "Light")
        light = tp.snapshot_theme()
        tp.save_ui_theme("kolo", "Dark")
        dark = tp.snapshot_theme()
        self.assertNotEqual(light["brandFill"], dark["brandFill"])
        self.assertNotEqual(light["brandLine"], dark["brandLine"])

    def test_preset_options_covers_every_preset(self) -> None:
        options = tp.preset_options()
        self.assertEqual(len(options), len(tp.THEME_PRESETS))
        self.assertEqual({o["id"] for o in options}, set(tp.THEME_PRESETS))

    def test_every_preset_has_both_variants(self) -> None:
        """两套变体缺一不可——深色下会取 dark.brand，缺了就退回默认蓝。"""
        for preset_id, preset in tp.THEME_PRESETS.items():
            for variant in ("light", "dark"):
                palette = preset.get(variant) or {}
                self.assertIn("brand", palette, f"{preset_id}.{variant} 缺 brand")
                self.assertIn("accent", palette, f"{preset_id}.{variant} 缺 accent")

    def test_blend_endpoints(self) -> None:
        self.assertEqual(tp.blend("#ffffff", 1.0, base="#000000"), "#ffffff")
        self.assertEqual(tp.blend("#ffffff", 0.0, base="#000000"), "#000000")

    def test_blend_bad_input_returns_input_unchanged(self) -> None:
        """派生失败不应让界面崩——原样返回，由调用方决定回退。"""
        self.assertEqual(tp.blend("not-a-color", 0.5), "not-a-color")

    def test_blend_short_hex_is_accepted(self) -> None:
        self.assertEqual(tp.blend("#fff", 1.0, base="#000000"), "#ffffff")

    def test_darken_and_lighten_move_in_expected_direction(self) -> None:
        self.assertEqual(tp.darken("#ffffff", 0.5), "#808080")
        self.assertEqual(tp.lighten("#000000", 0.5), "#808080")


if __name__ == "__main__":
    unittest.main()
