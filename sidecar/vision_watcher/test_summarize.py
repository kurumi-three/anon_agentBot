"""vision_watcher provider selection tests."""

import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from personai import settings_store
from personai.secret_store import ProviderSecretStore
from sidecar.vision_watcher.summarize import (
    find_vision_provider,
    generate_summary,
    load_model_providers,
    provider_missing_fields,
)


class FindVisionProviderTest(unittest.TestCase):
    def test_selected_enabled_provider_wins(self) -> None:
        providers = [
            {"id": "a", "enabled": True, "name": "A"},
            {"id": "b", "enabled": True, "name": "B"},
        ]

        self.assertEqual(find_vision_provider(providers, "b")["id"], "b")

    def test_disabled_selected_provider_is_not_used(self) -> None:
        providers = [
            {"id": "a", "enabled": False, "name": "A"},
            {"id": "b", "enabled": True, "name": "B"},
        ]

        with self.assertRaises(ValueError):
            find_vision_provider(providers, "a")

    def test_first_enabled_provider_is_default(self) -> None:
        providers = [
            {"id": "a", "enabled": False, "name": "A"},
            {"id": "b", "enabled": True, "name": "B"},
        ]

        self.assertEqual(find_vision_provider(providers)["id"], "b")


class GenerateSummaryValidationTest(unittest.TestCase):
    def test_missing_provider_fields_fail_before_network(self) -> None:
        with self.assertRaises(ValueError):
            generate_summary("base64", {"baseUrl": "", "apiKey": "key", "model": "m"})


class LoadModelProvidersSecretTest(unittest.TestCase):
    """磁盘 JSON 故意不存明文密钥,必须从安全存储灌回来。

    只 json.load 的旧实现让每轮都判定「缺 apiKey」→ 明明配了 vision 模型却
    一路降级到本地 OCR,启动时白白加载 PaddleOCR(桌宠打开很卡的主因之一)。
    """

    def setUp(self) -> None:
        self._old_dir = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name
        self.data_dir = Path(self._tmp.name)
        # 不碰真 DPAPI:用可逆编码替身,单测在任何平台都能跑
        self.store = ProviderSecretStore(
            self.data_dir / "provider-secrets.json",
            available=True,
            protector=lambda value: base64.b64encode(
                value.encode("utf-8")
            ).decode("ascii"),
            unprotector=lambda value: base64.b64decode(value).decode("utf-8"),
        )
        self._patch = patch.object(
            settings_store, "_provider_secret_store", return_value=self.store
        )
        self._patch.start()

    def tearDown(self) -> None:
        self._patch.stop()
        if self._old_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_dir
        self._tmp.cleanup()

    def _write_providers(self, data) -> None:
        (self.data_dir / "model-providers.json").write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8"
        )

    def test_stored_api_key_is_hydrated(self) -> None:
        self.store.update({"vision": "sk-stored"}, valid_ids={"vision"})
        self._write_providers(
            [
                {
                    "id": "vision",
                    "enabled": True,
                    "baseUrl": "https://x/v1",
                    "model": "gpt-4o",
                    "apiKeyStored": True,
                }
            ]
        )

        provider = find_vision_provider(load_model_providers(), "vision")

        self.assertEqual(provider_missing_fields(provider), [])
        self.assertEqual(provider["apiKey"], "sk-stored")

    def test_provider_without_stored_key_still_reports_missing(self) -> None:
        self._write_providers(
            [
                {
                    "id": "vision",
                    "enabled": True,
                    "baseUrl": "https://x/v1",
                    "model": "gpt-4o",
                }
            ]
        )

        provider = find_vision_provider(load_model_providers(), "vision")

        self.assertEqual(provider_missing_fields(provider), ["apiKey"])

    def test_missing_config_file_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            load_model_providers()


if __name__ == "__main__":
    unittest.main()
