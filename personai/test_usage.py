"""用量记录与聚合：各家 usage 字段解析、本地估算、记账、只读聚合。

时间用「现在」播种（不替换 _now_iso）：用量表只有 created_at 一列时间，
分桶走 reporting_time.local_logical_day，边界行为在 test_stats 已覆盖，
这里只验证「记进去的能读出来、来源和单价都对」。
"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from personai import provider_client
from personai.provider_client import ModelConfig, complete_chat, stream_chat
from personai import usage as usage_log, usage_store
from personai.config import get_personai_dir


class UsageParsingTest(unittest.TestCase):
    def test_openai_shape(self) -> None:
        parsed = usage_log.parse_usage(
            {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}
        )
        self.assertEqual((parsed.prompt_tokens, parsed.completion_tokens), (120, 30))
        self.assertFalse(parsed.estimated)

    def test_reasoning_tokens_are_reported_not_added_to_completion(self) -> None:
        """推理 token 已含在 completion_tokens 里（OpenAI/DeepSeek 口径），不能重复计。"""
        parsed = usage_log.parse_usage(
            {
                "prompt_tokens": 10,
                "completion_tokens": 100,
                "completion_tokens_details": {"reasoning_tokens": 60},
            }
        )
        self.assertEqual(parsed.completion_tokens, 100)
        self.assertEqual(parsed.reasoning_tokens, 60)

    def test_deepseek_cache_hit_field(self) -> None:
        parsed = usage_log.parse_usage(
            {"prompt_tokens": 1000, "completion_tokens": 5,
             "prompt_cache_hit_tokens": 800, "prompt_cache_miss_tokens": 200}
        )
        self.assertEqual(parsed.cached_tokens, 800)

    def test_kimi_top_level_cached_tokens(self) -> None:
        parsed = usage_log.parse_usage(
            {"prompt_tokens": 500, "completion_tokens": 5, "cached_tokens": 300}
        )
        self.assertEqual(parsed.cached_tokens, 300)

    def test_openai_prompt_details_cache_field(self) -> None:
        parsed = usage_log.parse_usage(
            {"prompt_tokens": 500, "completion_tokens": 5,
             "prompt_tokens_details": {"cached_tokens": 400}}
        )
        self.assertEqual(parsed.cached_tokens, 400)

    def test_anthropic_style_input_output(self) -> None:
        """中转端点的 Anthropic 口径：input_tokens 不含缓存读，要加回去才是总输入。"""
        parsed = usage_log.parse_usage(
            {"input_tokens": 100, "output_tokens": 20,
             "cache_read_input_tokens": 50, "cache_creation_input_tokens": 10}
        )
        self.assertEqual(parsed.prompt_tokens, 160)
        self.assertEqual(parsed.completion_tokens, 20)
        self.assertEqual(parsed.cached_tokens, 50)

    def test_cached_never_exceeds_prompt(self) -> None:
        parsed = usage_log.parse_usage(
            {"prompt_tokens": 100, "completion_tokens": 1, "cached_tokens": 999}
        )
        self.assertEqual(parsed.cached_tokens, 100)

    def test_missing_or_malformed_usage_returns_none(self) -> None:
        for raw in (None, {}, "nope", [], {"prompt_tokens": None, "completion_tokens": None}):
            self.assertIsNone(usage_log.parse_usage(raw), raw)

    def test_negative_and_text_numbers_are_clamped(self) -> None:
        parsed = usage_log.parse_usage(
            {"prompt_tokens": -5, "completion_tokens": "12"}
        )
        self.assertEqual(parsed.prompt_tokens, 0)
        self.assertEqual(parsed.completion_tokens, 12)


class EstimateTest(unittest.TestCase):
    def test_cjk_counts_more_than_ascii(self) -> None:
        chinese = usage_log.estimate_text_tokens("你好世界")
        ascii_text = usage_log.estimate_text_tokens("abcd")
        self.assertEqual(chinese, 2)  # 4 * 0.6 ≈ 2.4 → 2
        self.assertEqual(ascii_text, 1)  # 4 * 0.3 = 1.2 → 1
        self.assertGreater(chinese, ascii_text)

    def test_empty_text_is_zero(self) -> None:
        self.assertEqual(usage_log.estimate_text_tokens(""), 0)

    def test_messages_count_text_parts_and_tool_arguments(self) -> None:
        messages = [
            {"role": "system", "content": "你是助手"},
            {"role": "user", "content": [{"type": "text", "text": "hello world"},
                                         {"type": "image_url", "image_url": {"url": "data:..."}}]},
            {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "x", "arguments": '{"a":"bbbb"}'}}]},
        ]
        total = usage_log.estimate_messages_tokens(messages)
        self.assertGreater(total, 0)


class PricingTest(unittest.TestCase):
    def test_unpriced_when_both_sides_missing(self) -> None:
        self.assertIsNone(usage_log.normalize_pricing(None))
        self.assertIsNone(usage_log.normalize_pricing({}))
        self.assertIsNone(usage_log.normalize_pricing({"input": "", "output": ""}))
        self.assertIsNone(usage_log.normalize_pricing({"input": "abc", "output": "-1"}))

    def test_cached_price_falls_back_to_input_price(self) -> None:
        pricing = usage_log.normalize_pricing({"input": 2, "output": 8})
        self.assertEqual(pricing["cachedInput"], 2.0)

    def test_input_only_pricing_is_kept(self) -> None:
        pricing = usage_log.normalize_pricing({"input": "0.5"})
        self.assertEqual(pricing["input"], 0.5)
        self.assertEqual(pricing["output"], 0.0)

    def test_cost_discounts_cached_input(self) -> None:
        row = {"prompt_tokens": 1_000_000, "cached_tokens": 400_000, "completion_tokens": 0}
        pricing = {"input": 2.0, "output": 8.0, "cachedInput": 0.5}
        # 600k 按 2 元 + 400k 按 0.5 元 = 1.2 + 0.2
        self.assertAlmostEqual(usage_log.cost_of(row, pricing), 1.4)

    def test_cost_is_none_without_pricing(self) -> None:
        row = {"prompt_tokens": 10, "cached_tokens": 0, "completion_tokens": 10}
        self.assertIsNone(usage_log.cost_of(row, None))


class _IsolatedDataDir(unittest.TestCase):
    """所有落库测试共用的隔离：临时 PERSONAI_DATA_DIR，不碰真实数据目录。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("PERSONAI_DATA_DIR")
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name
        self.db = get_personai_dir() / "usage.db"

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old
        self._tmp.cleanup()

    def write_providers(self, providers: list[dict]) -> None:
        Path(self._tmp.name, "model-providers.json").write_text(
            json.dumps(providers, ensure_ascii=False), encoding="utf-8"
        )

    def write_sql(self, sql: str) -> None:
        """直接改库（回填旧时间等）。closing 而非 with——Connection 的 with 不关连接，
        在 Windows 上会留下句柄让临时目录删不掉。"""
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute(sql)
            conn.commit()

    def read_scalar(self, sql: str):
        with closing(sqlite3.connect(self.db)) as conn:
            return conn.execute(sql).fetchone()

    def seed(self, **kwargs) -> None:
        kwargs.setdefault("prompt_tokens", 100)
        kwargs.setdefault("completion_tokens", 20)
        usage_log.record(
            usage_log.Usage(
                prompt_tokens=kwargs.pop("prompt_tokens"),
                completion_tokens=kwargs.pop("completion_tokens"),
                cached_tokens=kwargs.pop("cached_tokens", 0),
                reasoning_tokens=kwargs.pop("reasoning_tokens", 0),
                estimated=kwargs.pop("estimated", False),
            ),
            **kwargs,
        )


class StorageTest(_IsolatedDataDir):
    def test_empty_database_returns_full_zero_structure(self) -> None:
        """库还不存在时也要给出完整结构，用量页才能正常渲染空态。"""
        result = usage_log.usage_overview(days=7)
        self.assertEqual(len(result["series"]), 7)
        self.assertEqual(result["totals"]["calls"], 0)
        self.assertIsNone(result["firstRecordAt"])
        self.assertFalse(self.db.exists(), "读路径不得创建用量库")

    def test_record_then_read_back(self) -> None:
        self.seed(source="desktop", provider_id="p1", provider_name="A", model="m1")
        result = usage_log.usage_overview(days=7)
        self.assertEqual(result["totals"]["calls"], 1)
        self.assertEqual(result["totals"]["promptTokens"], 100)
        self.assertEqual(result["totals"]["completionTokens"], 20)
        self.assertEqual(result["bySource"][0]["source"], "desktop")
        self.assertEqual(result["byModel"][0]["model"], "m1")
        self.assertIsNotNone(result["firstRecordAt"])
        self.assertEqual(sum(b["calls"] for b in result["series"]), 1)
        self.assertEqual(result["series"][-1]["calls"], 1, "今天的记录落在最后一个桶")

    def test_costs_come_from_provider_pricing(self) -> None:
        self.write_providers([
            {"id": "p1", "name": "A", "model": "m1", "enabled": True,
             "pricing": {"input": 2, "output": 8, "cachedInput": 0.5}},
        ])
        self.seed(source="desktop", provider_id="p1", model="m1",
                  prompt_tokens=1_000_000, completion_tokens=1_000_000,
                  cached_tokens=1_000_000)
        totals = usage_log.usage_overview(days=7)["totals"]
        # 输入全部命中缓存：100 万 * 0.5/百万 + 100 万 * 8/百万
        self.assertAlmostEqual(totals["cost"], 8.5)
        # 缓存命中算得上输入的一部分，不能既算缓存价又算输入价
        self.assertEqual(totals["unpricedCalls"], 0)

    def test_unpriced_calls_are_counted_and_left_null(self) -> None:
        """没填单价的调用不显示成 0 元，而是 cost=null + 明确计数。"""
        self.seed(source="desktop", provider_id="p1", model="m1")
        totals = usage_log.usage_overview(days=7)["totals"]
        self.assertIsNone(totals["cost"])
        self.assertEqual(totals["unpricedCalls"], 1)

    def test_estimated_calls_are_flagged(self) -> None:
        self.seed(source="diary", estimated=True)
        totals = usage_log.usage_overview(days=7)["totals"]
        self.assertEqual(totals["estimatedCalls"], 1)

    def test_rows_outside_the_window_are_excluded(self) -> None:
        self.seed(source="desktop")
        self.write_sql(f"UPDATE {usage_store.TABLE} SET created_at = '2020-01-01T00:00:00.000Z'")
        result = usage_log.usage_overview(days=7)
        self.assertEqual(result["totals"]["calls"], 0)
        self.assertIsNotNone(result["firstRecordAt"], "窗口外但有历史时仍要报出首条时间")

    def test_days_is_clamped_to_the_supported_range(self) -> None:
        self.assertLessEqual(usage_log.usage_overview(days=100000)["days"], usage_log.MAX_DAYS)
        self.assertGreaterEqual(usage_log.usage_overview(days=0)["days"], 1)

    def test_old_rows_are_pruned_on_write(self) -> None:
        self.seed(source="desktop")
        self.write_sql(f"UPDATE {usage_store.TABLE} SET created_at = '2000-01-01T00:00:00.000Z'")
        usage_store._last_pruned.clear()  # 清掉「本进程已清理过」的缓存，让这次写入真的执行清理
        self.seed(source="desktop")
        count = self.read_scalar(f"SELECT COUNT(*) FROM {usage_store.TABLE}")[0]
        self.assertEqual(count, 1, "超过保留期的旧行应被清理")

    def test_zero_token_records_are_skipped(self) -> None:
        """两端都是 0 的调用没有信息量，不落库，免得把调用次数灌水。"""
        self.seed(source="desktop", prompt_tokens=0, completion_tokens=0)
        self.assertFalse(self.db.exists())
        self.seed(source="desktop", prompt_tokens=0, completion_tokens=5)
        self.assertEqual(usage_log.usage_overview(days=7)["totals"]["calls"], 1)


class SourceTaggingTest(_IsolatedDataDir):
    def test_context_manager_tags_nested_calls_and_restores_after(self) -> None:
        with usage_log.usage_source("diary"):
            self.assertEqual(usage_log.current_source(), "diary")
            with usage_log.usage_source("memory"):
                self.assertEqual(usage_log.current_source(), "memory")
            self.assertEqual(usage_log.current_source(), "diary")
        self.assertEqual(usage_log.current_source(), "other")

    def test_source_does_not_leak_into_new_threads(self) -> None:
        """contextvar 不跨线程；没标注的线程记成 other，在仪表盘上能看出漏标。"""
        seen: list[str] = []

        def worker() -> None:
            seen.append(usage_log.current_source())

        with usage_log.usage_source("desktop"):
            thread = threading.Thread(target=worker)
            thread.start()
            thread.join()
        self.assertEqual(seen, ["other"])

    def test_session_id_is_recorded_from_the_context(self) -> None:
        with usage_log.usage_source("task", "s-1"):
            self.seed(source=None, provider_id="p1", model="m")
        self.assertEqual(
            self.read_scalar(f"SELECT source, session_id FROM {usage_store.TABLE}"),
            ("task", "s-1"),
        )


class _FakeResponse:
    def __init__(self, payload=None, status_code: int = 200, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text or json.dumps(payload or {})

    def json(self):
        return self._payload


class _FakeStream:
    def __init__(self, chunks: list[str], status_code: int = 200) -> None:
        self._chunks = chunks
        self.status_code = status_code

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_text(self):
        yield from self._chunks

    def read(self) -> bytes:
        return b"error body"


class ProviderIntegrationTest(_IsolatedDataDir):
    """真正跑一遍 provider_client 的记账路径（假 HTTP，不联网）。"""

    def test_complete_chat_records_provider_and_usage(self) -> None:
        cfg = ModelConfig("http://host/v1", "k", "model-x", 0.3,
                          provider_id="p1", provider_name="A")
        payload = {
            "choices": [{"message": {"content": "hi"}}],
            "usage": {"prompt_tokens": 42, "completion_tokens": 7},
        }
        with patch("personai.provider_client.httpx.post",
                   return_value=_FakeResponse(payload=payload)):
            with usage_log.usage_source("desktop"):
                complete_chat([{"role": "user", "content": "hi"}], config=cfg)
        result = usage_log.usage_overview(days=7)
        self.assertEqual(result["totals"]["promptTokens"], 42)
        row = result["byModel"][0]
        self.assertEqual((row["providerId"], row["providerName"], row["model"]), ("p1", "A", "model-x"))
        self.assertEqual(result["bySource"][0]["source"], "desktop")

    def test_missing_usage_is_estimated_and_flagged(self) -> None:
        cfg = ModelConfig("http://host/v1", "k", "model-x", 0.3, provider_id="p1")
        payload = {"choices": [{"message": {"content": "中文回复内容"}}]}
        with patch("personai.provider_client.httpx.post",
                   return_value=_FakeResponse(payload=payload)):
            complete_chat([{"role": "user", "content": "你好，请回答"}], config=cfg)
        totals = usage_log.usage_overview(days=7)["totals"]
        self.assertEqual(totals["calls"], 1)
        self.assertEqual(totals["estimatedCalls"], 1)
        self.assertGreater(totals["promptTokens"], 0)

    def test_stream_requests_usage_and_records_the_final_chunk(self) -> None:
        cfg = ModelConfig("http://host/v1", "k", "model-x", 0.3, provider_id="p1")
        chunks = [
            'data: {"choices":[{"delta":{"content":"你"}}]}\n',
            'data: {"choices":[{"delta":{"content":"好"}}]}\n',
            'data: {"choices":[],"usage":{"prompt_tokens":11,"completion_tokens":2}}\n',
            "data: [DONE]\n",
        ]
        provider_client._STREAM_USAGE_REJECTED.discard("http://host/v1")
        with patch("personai.provider_client.httpx.stream",
                   return_value=_FakeStream(chunks)) as stream:
            text = stream_chat([{"role": "user", "content": "hi"}], config=cfg)
        self.assertEqual(text, "你好")
        self.assertTrue(stream.call_args.kwargs["json"]["stream_options"]["include_usage"])
        totals = usage_log.usage_overview(days=7)["totals"]
        self.assertEqual(totals["promptTokens"], 11)
        self.assertEqual(totals["estimatedCalls"], 0, "端点回了用量就不该再估算")

    def test_late_usage_chunk_wins_over_earlier_value(self) -> None:
        """有的网关把 usage 放倒数第二帧、末帧给空值：取最后一次非空。"""
        cfg = ModelConfig("http://host/v1", "k", "model-x", 0.3, provider_id="p1")
        chunks = [
            'data: {"choices":[{"delta":{"content":"a"}}],"usage":{"prompt_tokens":999}}\n',
            'data: {"choices":[],"usage":{"prompt_tokens":33}}\n',
            'data: {"choices":[]}\n',
            "data: [DONE]\n",
        ]
        provider_client._STREAM_USAGE_REJECTED.discard("http://host/v1")
        with patch("personai.provider_client.httpx.stream",
                   return_value=_FakeStream(chunks)):
            stream_chat([{"role": "user", "content": "hi"}], config=cfg)
        self.assertEqual(usage_log.usage_overview(days=7)["totals"]["promptTokens"], 33)

    def test_endpoint_rejecting_stream_options_is_retried_without_it(self) -> None:
        """Mistral 一类端点会 400 拒绝 stream_options：去掉字段重发，并记住这个地址。"""
        cfg = ModelConfig("http://picky/v1", "k", "model-x", 0.3, provider_id="p1")
        good = _FakeStream(['data: {"choices":[{"delta":{"content":"ok"}}]}\n',
                            "data: [DONE]\n"])
        rejected = _FakeStream([], status_code=400)
        provider_client._STREAM_USAGE_REJECTED.discard("http://picky/v1")
        try:
            with patch("personai.provider_client.httpx.stream",
                       side_effect=[rejected, good]) as stream:
                self.assertEqual(stream_chat([{"role": "user", "content": "hi"}], config=cfg), "ok")
            first, second = stream.call_args_list
            self.assertIn("stream_options", first.kwargs["json"])
            self.assertNotIn("stream_options", second.kwargs["json"])
            self.assertIn("http://picky/v1", provider_client._STREAM_USAGE_REJECTED)
        finally:
            provider_client._STREAM_USAGE_REJECTED.discard("http://picky/v1")

    def test_other_400_is_not_remembered_as_rejecting_stream_options(self) -> None:
        """别的 400（如上下文超长）不能把端点永久记成「不认 stream_options」——
        记错了这个地址从此再不发用量字段，会白丢统计。

        去掉字段重发一次是可以接受的：请求本来就要失败，多一次失败 POST 不会被计费。
        """
        cfg = ModelConfig("http://host2/v1", "k", "model-x", 0.3, provider_id="p1")
        provider_client._STREAM_USAGE_REJECTED.discard("http://host2/v1")
        with patch("personai.provider_client.httpx.stream",
                   return_value=_FakeStream([], status_code=400)) as stream:
            with self.assertRaises(RuntimeError):
                stream_chat([{"role": "user", "content": "hi"}], config=cfg)
        self.assertNotIn("http://host2/v1", provider_client._STREAM_USAGE_REJECTED)
        self.assertIn("stream_options", stream.call_args_list[0].kwargs["json"])
        self.assertNotIn("stream_options", stream.call_args_list[1].kwargs["json"])


if __name__ == "__main__":
    unittest.main()
