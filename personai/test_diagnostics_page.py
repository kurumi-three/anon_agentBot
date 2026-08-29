"""诊断页要能真的建出来,并把站点规则显示对。

页面代码平时没有测试覆盖(要拉 qfluentwidgets),但这次动了它的构造和
刷新逻辑,至少要保证:能实例化、规则能显示、清空按钮真的清得掉。
"""
from __future__ import annotations

import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from personai.tools import site_rules  # noqa: E402


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    return app if isinstance(app, QApplication) else QApplication([])


class DiagnosticsSiteRulesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = _ensure_app()

    def setUp(self) -> None:
        self._old = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old
        self._tmp.cleanup()

    def _page(self):
        from personai.diagnostics_page import DiagnosticsPage

        page = DiagnosticsPage()
        page._refresh_timer.stop()  # 别让 3s 定时器在测试里乱跑
        return page

    def test_page_builds_with_no_rules(self) -> None:
        page = self._page()
        self.assertIn("site_rules", page._cards)
        self.assertFalse(
            page._clear_rules_btn.isEnabled(), "没有规则时清空按钮该是灰的"
        )

    def test_learned_rule_shows_up(self) -> None:
        site_rules.remember_rule(
            "https://db.test/sjzmm/", "https://db.test/sjzmm/data/x.json"
        )

        page = self._page()

        self.assertTrue(page._clear_rules_btn.isEnabled())
        self.assertEqual(len(site_rules.describe_rules()), 1)

    def test_clear_button_empties_the_store(self) -> None:
        site_rules.remember_rule("https://db.test/a/", "https://db.test/a.json")
        page = self._page()

        page._clear_site_rules()

        self.assertEqual(site_rules.load_rules(), [])
        self.assertFalse(page._clear_rules_btn.isEnabled(), "清完按钮要变灰")


if __name__ == "__main__":
    unittest.main()
