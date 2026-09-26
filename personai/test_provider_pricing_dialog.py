"""模型编辑框的单价字段，以及单价经 settings_store 落盘后不丢。

单价是「用量统计」估算花费的唯一输入，被静默丢掉的话仪表盘会一直显示未定价，
所以这里同时测表单校验和磁盘往返。

需要 QApplication，按仓库约定单独跑：
    venv/Scripts/python.exe -m unittest personai.test_provider_pricing_dialog
"""
from __future__ import annotations

import os
import tempfile
import unittest

from PySide6.QtWidgets import QApplication

from .provider_edit_dialog import ProviderEditDialog
from .settings_store import load_provider_settings, save_provider_settings

_app = QApplication.instance() or QApplication([])


def _provider(**overrides) -> dict:
    provider = {
        "id": "p1",
        "name": "本地",
        "type": "openai-compatible",
        "baseUrl": "http://host/v1",
        "apiKey": "",
        "model": "m1",
        "enabled": True,
    }
    provider.update(overrides)
    return provider


class ProviderPricingDialogTest(unittest.TestCase):
    def _dialog(self, provider: dict | None = None) -> ProviderEditDialog:
        dialog = ProviderEditDialog(None, provider=provider)
        self.addCleanup(dialog.deleteLater)
        return dialog

    def test_prices_are_filled_back_into_the_form_and_written_out(self) -> None:
        dialog = self._dialog(_provider(pricing={"input": 2, "output": 8, "cachedInput": 0.5}))
        self.assertEqual(dialog.price_input.text(), "2")
        self.assertEqual(dialog.price_output.text(), "8")
        self.assertEqual(dialog.price_cached.text(), "0.5")
        built = dialog._build_provider()
        self.assertEqual(built["pricing"], {"input": 2.0, "output": 8.0, "cachedInput": 0.5})

    def test_a_provider_without_prices_saves_an_empty_mapping(self) -> None:
        """不填单价要写 {} 而不是缺字段——用量页据此把这段花费显示成「—」。"""
        dialog = self._dialog(_provider())
        self.assertEqual(dialog.price_input.text(), "")
        self.assertEqual(dialog._build_provider()["pricing"], {})

    def test_cache_price_may_be_left_blank(self) -> None:
        dialog = self._dialog(_provider(pricing={"input": 3}))
        self.assertEqual(dialog._build_provider()["pricing"], {"input": 3.0})

    def test_price_outside_the_mapping_is_ignored(self) -> None:
        """其它键（历史遗留/手改的 json）不该被带进新记录。"""
        dialog = self._dialog(_provider(pricing={"input": 1, "batch": 9}))
        self.assertEqual(dialog._build_provider()["pricing"], {"input": 1.0})

    def test_text_price_is_refused_and_keeps_the_dialog_open(self) -> None:
        dialog = self._dialog(_provider())
        dialog.price_output.setText("八块")
        errors: list[str] = []
        dialog._error_dialog = lambda title, message: errors.append(title)
        self.assertIsNone(dialog._build_provider())
        self.assertTrue(errors, "非数字单价必须报错，不能静默当 0")

    def test_negative_price_is_refused(self) -> None:
        dialog = self._dialog(_provider())
        dialog.price_cached.setText("-1")
        dialog._error_dialog = lambda title, message: None
        self.assertIsNone(dialog._build_provider())


class PricingPersistenceTest(unittest.TestCase):
    """单价要能穿过 DPAPI 密钥清洗那一段写进 model-providers.json。"""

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

    def test_prices_survive_a_save_and_reload(self) -> None:
        settings = load_provider_settings()
        settings.providers = [
            _provider(pricing={"input": 1.5, "output": 6, "cachedInput": 0.15}),
        ]
        save_provider_settings(settings)
        reloaded = load_provider_settings()
        self.assertEqual(
            reloaded.providers[0]["pricing"],
            {"input": 1.5, "output": 6, "cachedInput": 0.15},
        )

    def test_saving_without_prices_leaves_no_stale_prices(self) -> None:
        """清空单价后不能再留着旧价——否则用量页会按作废的价格算钱。"""
        settings = load_provider_settings()
        settings.providers = [_provider(pricing={"input": 1})]
        save_provider_settings(settings)
        # 编辑框在清空三个输入后写出的就是 pricing: {}（而不是删掉这个键）
        settings.providers = [_provider(pricing={})]
        save_provider_settings(settings)
        self.assertEqual(load_provider_settings().providers[0].get("pricing"), {})


if __name__ == "__main__":
    unittest.main()
