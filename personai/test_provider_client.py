"""Provider config resolution and chat completion parsing tests (no network)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from personai.provider_client import (
    ModelConfig,
    Provider,
    _parse_sse,
    complete_chat,
    load_providers,
    resolve_model_config,
    resolve_model_config_by_id,
    stream_chat,
    test_connection,
)

_ENV_KEYS = [
    prefix + field
    for prefix in ("AI_", "WORK_MODE_", "COMPANION_MODE_")
    for field in ("BASE_URL", "API_KEY", "MODEL", "TEMPERATURE")
]


class ProviderTestBase(unittest.TestCase):
    """隔离 PERSONAI_DATA_DIR 与全部 AI_*/模式 env,防止宿主机配置串进测试。"""

    def setUp(self) -> None:
        self._saved_env: dict[str, str | None] = {}
        for key in ["PERSONAI_DATA_DIR", *_ENV_KEYS]:
            self._saved_env[key] = os.environ.pop(key, None)
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name
        self.data_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()

    def write_json(self, name: str, data) -> None:
        (self.data_dir / name).write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8"
        )

    def write_provider(self, pid: str, *, enabled: bool = True, **overrides) -> dict:
        p = {
            "id": pid,
            "name": pid,
            "baseUrl": f"http://host/{pid}/v1",
            "apiKey": f"key-{pid}",
            "model": f"model-{pid}",
            "temperature": 0.5,
            "enabled": enabled,
        }
        p.update(overrides)
        return p


class RedactedReprTest(unittest.TestCase):
    """api_key 绝不能出现在 repr 里(否则会随日志/traceback 泄漏进 personai.log)。"""

    def test_model_config_repr_hides_key_keeps_diagnostics(self) -> None:
        r = repr(ModelConfig("http://host/v1", "sk-super-secret", "gpt-x", 0.3))
        self.assertNotIn("sk-super-secret", r)
        self.assertIn("api_key=<set>", r)
        self.assertIn("http://host/v1", r)  # 非密钥字段仍可见,便于排障
        self.assertIn("gpt-x", r)

    def test_model_config_repr_marks_empty_key(self) -> None:
        self.assertIn("api_key=<empty>", repr(ModelConfig("http://h/v1", "", "m", 0.7)))

    def test_provider_repr_hides_key(self) -> None:
        p = Provider("p1", "Local", "http://h/v1", "sk-leak-me", "m", 0.5, True)
        r = repr(p)
        self.assertNotIn("sk-leak-me", r)
        self.assertIn("api_key=<set>", r)
        self.assertIn("id='p1'", r)

    def test_repr_used_in_container_and_fstring(self) -> None:
        # 列表/f-string 场景(最可能出现在日志语句里)也不泄漏
        cfg = ModelConfig("http://h/v1", "sk-secret", "m", 0.7)
        self.assertNotIn("sk-secret", str([cfg]))
        self.assertNotIn("sk-secret", f"{cfg}")

    def test_eq_still_works_key_included(self) -> None:
        # 自定义 repr 不应破坏 dataclass 生成的 __eq__(api_key 仍参与相等判断)
        a = ModelConfig("http://h/v1", "k1", "m", 0.7)
        self.assertEqual(a, ModelConfig("http://h/v1", "k1", "m", 0.7))
        self.assertNotEqual(a, ModelConfig("http://h/v1", "k2", "m", 0.7))


class LoadProvidersTest(ProviderTestBase):
    def test_missing_or_malformed_file_returns_empty(self) -> None:
        self.assertEqual(load_providers(), [])
        self.write_json("model-providers.json", {"not": "a list"})
        self.assertEqual(load_providers(), [])

    def test_fills_defaults_and_skips_non_dict_entries(self) -> None:
        self.write_json(
            "model-providers.json",
            [{"id": "p1", "baseUrl": "http://h/v1"}, "bad", 42],
        )
        providers = load_providers()
        self.assertEqual(len(providers), 1)
        p = providers[0]
        self.assertEqual(p.name, "p1")  # name 缺省回退 id
        self.assertEqual(p.temperature, 0.7)
        self.assertTrue(p.enabled)


class ResolveModelConfigTest(ProviderTestBase):
    def test_mode_specific_provider_wins_over_global_default(self) -> None:
        self.write_json(
            "model-providers.json",
            [self.write_provider("global"), self.write_provider("work-only")],
        )
        self.write_json("app-config.json", {"selectedProviderId": "global"})
        self.write_json("mode-state.json", {"workProviderId": "work-only"})

        self.assertEqual(resolve_model_config("work").model, "model-work-only")
        self.assertEqual(resolve_model_config("companion").model, "model-global")
        self.assertEqual(resolve_model_config("default").model, "model-global")

    def test_disabled_selected_provider_falls_back_to_first_enabled(self) -> None:
        self.write_json(
            "model-providers.json",
            [
                self.write_provider("off", enabled=False),
                self.write_provider("on"),
            ],
        )
        self.write_json("app-config.json", {"selectedProviderId": "off"})
        self.assertEqual(resolve_model_config("default").model, "model-on")

    def test_provider_missing_required_field_falls_back_to_env(self) -> None:
        self.write_json(
            "model-providers.json", [self.write_provider("p1", apiKey="")]
        )
        os.environ["AI_BASE_URL"] = "http://env/v1"
        os.environ["AI_API_KEY"] = "env-key"
        os.environ["AI_MODEL"] = "env-model"
        cfg = resolve_model_config("default")
        self.assertEqual(cfg.model, "env-model")

    def test_env_fallback_prefers_mode_specific_vars(self) -> None:
        os.environ["AI_BASE_URL"] = "http://env/v1"
        os.environ["AI_API_KEY"] = "env-key"
        os.environ["AI_MODEL"] = "env-model"
        os.environ["WORK_MODE_MODEL"] = "work-model"
        os.environ["WORK_MODE_TEMPERATURE"] = "0.1"
        cfg = resolve_model_config("work")
        self.assertEqual(cfg.model, "work-model")
        self.assertEqual(cfg.temperature, 0.1)
        self.assertEqual(resolve_model_config("companion").model, "env-model")

    def test_no_providers_and_no_env_raises(self) -> None:
        with self.assertRaises(ValueError):
            resolve_model_config("default")


class ResolveByIdTest(ProviderTestBase):
    def test_finds_provider_by_id(self) -> None:
        self.write_json(
            "model-providers.json",
            [self.write_provider("p1"), self.write_provider("p2")],
        )
        cfg = resolve_model_config_by_id("p2")
        self.assertIsNotNone(cfg)
        self.assertEqual(cfg.model, "model-p2")

    def test_missing_id_or_incomplete_provider_returns_none(self) -> None:
        self.write_json("model-providers.json", [self.write_provider("p1", model="")])
        self.assertIsNone(resolve_model_config_by_id(None))
        self.assertIsNone(resolve_model_config_by_id(""))
        self.assertIsNone(resolve_model_config_by_id("nope"))
        self.assertIsNone(resolve_model_config_by_id("p1"))  # 缺 model 字段


class _FakeResponse:
    def __init__(self, status_code: int = 200, text: str = "", payload=None) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text if text else json.dumps(payload or {})

    def json(self):
        return self._payload


_CFG = ModelConfig("http://host/v1", "key", "model-x", 0.3)


class CompleteChatTest(ProviderTestBase):
    def test_returns_assistant_content_and_builds_request(self) -> None:
        payload = {"choices": [{"message": {"content": "你好"}}]}
        with patch(
            "personai.provider_client.httpx.post",
            return_value=_FakeResponse(payload=payload),
        ) as mock_post:
            reply = complete_chat(
                [{"role": "user", "content": "hi"}], config=_CFG, max_tokens=64
            )
        self.assertEqual(reply, "你好")
        kwargs = mock_post.call_args.kwargs
        self.assertEqual(mock_post.call_args.args[0], "http://host/v1/chat/completions")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer key")
        self.assertEqual(kwargs["json"]["model"], "model-x")
        self.assertEqual(kwargs["json"]["max_tokens"], 64)
        self.assertFalse(kwargs["json"]["stream"])

    def test_http_error_raises_runtime_error(self) -> None:
        with patch(
            "personai.provider_client.httpx.post",
            return_value=_FakeResponse(status_code=401, text="unauthorized"),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                complete_chat([{"role": "user", "content": "hi"}], config=_CFG)
        self.assertIn("401", str(ctx.exception))

    def test_sse_body_fallback_despite_stream_false(self) -> None:
        body = (
            'data: {"choices":[{"delta":{"content":"你"}}]}\n'
            'data: {"choices":[{"delta":{"content":"好"}}]}\n'
            "data: [DONE]\n"
        )
        with patch(
            "personai.provider_client.httpx.post",
            return_value=_FakeResponse(text=body),
        ):
            reply = complete_chat([{"role": "user", "content": "hi"}], config=_CFG)
        self.assertEqual(reply, "你好")

    def test_empty_content_raises(self) -> None:
        payload = {"choices": [{"message": {"content": ""}}]}
        with patch(
            "personai.provider_client.httpx.post",
            return_value=_FakeResponse(payload=payload),
        ):
            with self.assertRaises(RuntimeError):
                complete_chat([{"role": "user", "content": "hi"}], config=_CFG)


class ParseSseTest(unittest.TestCase):
    def test_concatenates_deltas_and_stops_at_done(self) -> None:
        body = (
            'data: {"choices":[{"delta":{"content":"a"}}]}\n'
            "data: 不是 JSON 的行被跳过\n"
            'data: {"choices":[{"delta":{"content":"b"}}]}\n'
            "data: [DONE]\n"
            'data: {"choices":[{"delta":{"content":"after-done"}}]}\n'
        )
        self.assertEqual(_parse_sse(body), "ab")

    def test_no_content_raises(self) -> None:
        with self.assertRaises(RuntimeError):
            _parse_sse("data: [DONE]\n")


class _FakeStream:
    """httpx.stream 的替身:按给定分块吐 SSE 文本。"""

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


class StreamChatTest(ProviderTestBase):
    def test_reassembles_lines_split_across_chunks(self) -> None:
        # 一行 SSE 被拆在两个 chunk 里,靠缓冲区拼回来
        chunks = [
            'data: {"choices":[{"delta":{"con',
            'tent":"你"}}]}\ndata: {"choices":[{"delta":{"content":"好"}}]}\n',
            "data: [DONE]\n",
        ]
        deltas: list[str] = []
        with patch(
            "personai.provider_client.httpx.stream",
            return_value=_FakeStream(chunks),
        ):
            full = stream_chat(
                [{"role": "user", "content": "hi"}],
                config=_CFG,
                on_delta=deltas.append,
            )
        self.assertEqual(full, "你好")
        self.assertEqual(deltas, ["你", "好"])

    def test_should_stop_halts_collection(self) -> None:
        chunks = [
            'data: {"choices":[{"delta":{"content":"a"}}]}\n',
            'data: {"choices":[{"delta":{"content":"b"}}]}\n',
        ]
        with patch(
            "personai.provider_client.httpx.stream",
            return_value=_FakeStream(chunks),
        ):
            full = stream_chat(
                [{"role": "user", "content": "hi"}],
                config=_CFG,
                should_stop=lambda: True,
            )
        self.assertEqual(full, "")

    def test_http_error_raises(self) -> None:
        with patch(
            "personai.provider_client.httpx.stream",
            return_value=_FakeStream([], status_code=500),
        ):
            with self.assertRaises(RuntimeError):
                stream_chat([{"role": "user", "content": "hi"}], config=_CFG)


class TestConnectionTest(ProviderTestBase):
    def test_missing_fields_fail_fast_without_request(self) -> None:
        ok, msg = test_connection(ModelConfig("", "k", "m", 0.7))
        self.assertFalse(ok)
        self.assertIn("Base URL", msg)
        ok, msg = test_connection(ModelConfig("http://h/v1", "k", "", 0.7))
        self.assertFalse(ok)
        self.assertIn("模型", msg)

    def test_maps_errors_to_readable_messages(self) -> None:
        cases = [
            (httpx.ConnectError("refused"), "无法连接"),
            (RuntimeError("Provider request failed: 401 x"), "鉴权失败"),
            (RuntimeError("Provider request failed: 404 x"), "404"),
        ]
        for exc, expected in cases:
            with patch("personai.provider_client.complete_chat", side_effect=exc):
                ok, msg = test_connection(_CFG)
            self.assertFalse(ok)
            self.assertIn(expected, msg)

    def test_success_includes_reply_snippet(self) -> None:
        with patch(
            "personai.provider_client.complete_chat", return_value="pong\n第二行"
        ):
            ok, msg = test_connection(_CFG)
        self.assertTrue(ok)
        self.assertIn("pong 第二行", msg)


if __name__ == "__main__":
    unittest.main()
