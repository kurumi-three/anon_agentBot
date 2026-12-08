"""Unit tests for default-model fallback classification and cooldown table."""
from __future__ import annotations

import unittest

import httpx

from personai.providers import fallback
from personai.providers.provider_protocols import ProviderHTTPError
from personai.providers.provider_transport import RequestCancelled, RequestDeadlineExceeded


class ModelFallbackTests(unittest.TestCase):
    def test_account_problem_matches_english_and_chinese_messages(self) -> None:
        self.assertTrue(fallback.account_problem("Error: insufficient_quota for project"))
        self.assertTrue(fallback.account_problem("令牌无效或已过期"))
        self.assertTrue(fallback.account_problem("当前账户余额不足"))
        self.assertFalse(fallback.account_problem("invalid JSON schema in tools[0]"))

    def test_classify_switches_only_on_provider_faults(self) -> None:
        v_429 = fallback.classify(ProviderHTTPError(429, "rate limited"))
        self.assertTrue(v_429.switch)
        self.assertEqual(v_429.rest_seconds, fallback.SHORT_REST_SECONDS)

        v_401 = fallback.classify(ProviderHTTPError(401, "unauthorized"))
        self.assertTrue(v_401.switch)
        self.assertEqual(v_401.rest_seconds, fallback.LONG_REST_SECONDS)

        v_400_account = fallback.classify(ProviderHTTPError(400, "insufficient_quota"))
        self.assertTrue(v_400_account.switch)
        self.assertEqual(v_400_account.rest_seconds, fallback.LONG_REST_SECONDS)

        self.assertFalse(fallback.classify(ProviderHTTPError(400, "bad parameter")).switch)
        self.assertFalse(fallback.classify(ProviderHTTPError(504, "gateway timeout")).switch)
        self.assertFalse(fallback.classify(RequestCancelled("user cancelled")).switch)
        self.assertFalse(fallback.classify(RequestDeadlineExceeded("deadline")).switch)
        self.assertTrue(fallback.classify(httpx.ConnectError("refused")).switch)

    def test_rest_table_expires_and_lifts_entries(self) -> None:
        now = [100.0]
        table = fallback.RestTable(clock=lambda: now[0], wall=lambda: now[0])
        table.rest("p_primary", 60, "http-429")
        self.assertTrue(table.resting("p_primary"))

        now[0] = 159.0
        self.assertTrue(table.resting("p_primary"))

        now[0] = 161.0
        self.assertFalse(table.resting("p_primary"))

        table.rest("p_backup", 600, "http-401")
        table.clear()
        self.assertFalse(table.resting("p_backup"))


if __name__ == "__main__":
    unittest.main()
