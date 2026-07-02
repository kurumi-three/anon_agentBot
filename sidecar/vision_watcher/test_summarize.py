"""vision_watcher provider selection tests."""

import unittest

from sidecar.vision_watcher.summarize import find_vision_provider, generate_summary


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


if __name__ == "__main__":
    unittest.main()
