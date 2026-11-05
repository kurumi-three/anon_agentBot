"""Provider config resolution and chat completion parsing tests (no network)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from personai.providers.provider_transport import RequestCancelled, RequestDeadlineExceeded
from pathlib import Path
from unittest.mock import patch

import httpx

from personai.providers.model_config import ModelConfig, Provider, load_providers, resolve_model_config, resolve_model_config_by_id
from personai.providers.requests import _parse_sse
from personai.providers.model_service import get_model_service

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
    """api_key 绝不能出现在 repr 里(否则会随日志/traceback 泄漏进 personai.common.log)。"""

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
    def test_image_capability_survives_default_and_explicit_resolution(self):
        for declared, expected in ((True, True), (False, False), ("false", False), (None, False)):
            with self.subTest(declared=declared):
                provider = self.write_provider("image-model", supportsImages=declared)
                self.write_json("model-providers.json", [provider])
                self.write_json("app-config.json", {"selectedProviderId": "image-model"})
                self.assertIs(load_providers()[0].supports_images, expected)
                self.assertIs(resolve_model_config().supports_images, expected)
                self.assertIs(resolve_model_config_by_id("image-model").supports_images, expected)

    def test_legacy_provider_defaults_to_text_routing(self):
        self.write_json("model-providers.json", [self.write_provider("legacy")])
        self.assertFalse(resolve_model_config().supports_images)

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
    def test_legacy_mode_state_is_ignored_in_unified_model_selection(self) -> None:
        self.write_json(
            "model-providers.json",
            [self.write_provider("global"), self.write_provider("work-only")],
        )
        self.write_json("app-config.json", {"selectedProviderId": "global"})
        self.write_json("mode-state.json", {"workProviderId": "work-only"})

        self.assertEqual(resolve_model_config("work").model, "model-global")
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

    def test_local_provider_without_api_key_is_valid(self) -> None:
        self.write_json(
            "model-providers.json", [self.write_provider("p1", apiKey="")]
        )
        cfg = resolve_model_config("default")
        self.assertEqual(cfg.model, "model-p1")
        self.assertEqual(cfg.api_key, "")

    def test_env_fallback_does_not_require_api_key(self) -> None:
        os.environ["AI_BASE_URL"] = "http://env/v1"
        os.environ["AI_MODEL"] = "env-model"
        cfg = resolve_model_config("default")
        self.assertEqual(cfg.model, "env-model")
        self.assertEqual(cfg.api_key, "")

    def test_env_fallback_uses_unified_vars_for_legacy_modes(self) -> None:
        os.environ["AI_BASE_URL"] = "http://env/v1"
        os.environ["AI_API_KEY"] = "env-key"
        os.environ["AI_MODEL"] = "env-model"
        os.environ["WORK_MODE_MODEL"] = "work-model"
        os.environ["WORK_MODE_TEMPERATURE"] = "0.1"
        cfg = resolve_model_config("work")
        self.assertEqual(cfg.model, "env-model")
        self.assertEqual(cfg.temperature, 0.7)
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
            "personai.providers.requests._post",
            return_value=_FakeResponse(payload=payload),
        ) as mock_post:
            reply = get_model_service().complete_chat(
                [{"role": "user", "content": "hi"}], config=_CFG, max_tokens=64
            )
        self.assertEqual(reply, "你好")
        kwargs = mock_post.call_args.kwargs
        self.assertEqual(mock_post.call_args.args[0], "http://host/v1/chat/completions")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer key")
        self.assertEqual(kwargs["json"]["model"], "model-x")
        self.assertEqual(kwargs["json"]["max_tokens"], 64)
        self.assertFalse(kwargs["json"]["stream"])

    def test_empty_api_key_omits_authorization_header(self) -> None:
        payload = {"choices": [{"message": {"content": "local"}}]}
        cfg = ModelConfig("http://localhost:11434/v1", "", "qwen", 0.3)
        with patch(
            "personai.providers.requests._post",
            return_value=_FakeResponse(payload=payload),
        ) as mock_post:
            self.assertEqual(
                get_model_service().complete_chat([{"role": "user", "content": "hi"}], config=cfg),
                "local",
            )
        headers = mock_post.call_args.kwargs["headers"]
        self.assertEqual(headers, {"Content-Type": "application/json"})

    def test_http_error_raises_runtime_error(self) -> None:
        with patch(
            "personai.providers.requests._post",
            return_value=_FakeResponse(status_code=401, text="unauthorized"),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                get_model_service().complete_chat([{"role": "user", "content": "hi"}], config=_CFG)
        self.assertIn("401", str(ctx.exception))

    def test_sse_body_fallback_despite_stream_false(self) -> None:
        body = (
            'data: {"choices":[{"delta":{"content":"你"}}]}\n'
            'data: {"choices":[{"delta":{"content":"好"}}]}\n'
            "data: [DONE]\n"
        )
        with patch(
            "personai.providers.requests._post",
            return_value=_FakeResponse(text=body),
        ):
            reply = get_model_service().complete_chat([{"role": "user", "content": "hi"}], config=_CFG)
        self.assertEqual(reply, "你好")

    def test_empty_content_raises(self) -> None:
        payload = {"choices": [{"message": {"content": ""}}]}
        with patch(
            "personai.providers.requests._post",
            return_value=_FakeResponse(payload=payload),
        ):
            with self.assertRaises(RuntimeError):
                get_model_service().complete_chat([{"role": "user", "content": "hi"}], config=_CFG)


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
    def test_empty_api_key_omits_authorization_header(self) -> None:
        cfg = ModelConfig("http://localhost:1234/v1", "", "local", 0.3)
        with patch(
            "personai.providers.requests._stream",
            return_value=_FakeStream(_GOOD_STREAM_CHUNKS),
        ) as mock_stream:
            self.assertEqual(
                get_model_service().stream_chat([{"role": "user", "content": "hi"}], config=cfg),
                "你好",
            )
        self.assertNotIn(
            "Authorization",
            mock_stream.call_args.kwargs["headers"],
        )

    def test_reassembles_lines_split_across_chunks(self) -> None:
        # 一行 SSE 被拆在两个 chunk 里,靠缓冲区拼回来
        chunks = [
            'data: {"choices":[{"delta":{"con',
            'tent":"你"}}]}\ndata: {"choices":[{"delta":{"content":"好"}}]}\n',
            "data: [DONE]\n",
        ]
        deltas: list[str] = []
        with patch(
            "personai.providers.requests._stream",
            return_value=_FakeStream(chunks),
        ):
            full = get_model_service().stream_chat(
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
            "personai.providers.requests._stream",
            return_value=_FakeStream(chunks),
        ):
            full = get_model_service().stream_chat(
                [{"role": "user", "content": "hi"}],
                config=_CFG,
                should_stop=lambda: True,
            )
        self.assertEqual(full, "")

    def test_http_error_raises(self) -> None:
        with patch(
            "personai.providers.requests._stream",
            return_value=_FakeStream([], status_code=500),
        ):
            with self.assertRaises(RuntimeError):
                get_model_service().stream_chat([{"role": "user", "content": "hi"}], config=_CFG)


class _RaisingStream:
    """先吐若干 chunk,再从 iter_text 抛异常——模拟"已产出后中断"。"""

    def __init__(self, chunks: list[str], exc: Exception) -> None:
        self._chunks = chunks
        self._exc = exc
        self.status_code = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_text(self):
        yield from self._chunks
        raise self._exc

    def read(self) -> bytes:
        return b""


_OK_PAYLOAD = {"choices": [{"message": {"content": "ok"}}]}
_GOOD_STREAM_CHUNKS = [
    'data: {"choices":[{"delta":{"content":"你"}}]}\n',
    'data: {"choices":[{"delta":{"content":"好"}}]}\n',
    "data: [DONE]\n",
]


class RetryTest(ProviderTestBase):
    """连接阶段失败才重试;可能已送达的错误(ReadTimeout 等)绝不重试。"""

    def test_complete_chat_retries_connect_error_then_succeeds(self) -> None:
        posts = [
            httpx.ConnectError("refused"),
            httpx.ConnectError("refused"),
            _FakeResponse(payload=_OK_PAYLOAD),
        ]
        with patch("personai.providers.requests.time.sleep") as sleep, patch(
            "personai.providers.requests._post", side_effect=posts
        ) as post:
            reply = get_model_service().complete_chat([{"role": "user", "content": "hi"}], config=_CFG)
        self.assertEqual(reply, "ok")
        self.assertEqual(post.call_count, 3)  # 2 次失败 + 1 次成功
        # 线性退避总时长 0.5 + 1.0(切片睡眠,按各片求和验证)
        self.assertAlmostEqual(
            sum(c.args[0] for c in sleep.call_args_list), 1.5, places=6
        )

    def test_complete_chat_exhausts_retries_and_raises(self) -> None:
        with patch("personai.providers.requests.time.sleep"), patch(
            "personai.providers.requests._post",
            side_effect=httpx.ConnectTimeout("timeout"),
        ) as post:
            with self.assertRaises(httpx.ConnectTimeout):
                get_model_service().complete_chat([{"role": "user", "content": "hi"}], config=_CFG)
        self.assertEqual(post.call_count, 3)  # 首次 + _DEFAULT_RETRIES(2)

    def test_complete_chat_does_not_retry_read_timeout(self) -> None:
        # ReadTimeout:请求可能已送达并被处理,POST 非幂等,不能重试
        with patch("personai.providers.requests.time.sleep") as sleep, patch(
            "personai.providers.requests._post",
            side_effect=httpx.ReadTimeout("read"),
        ) as post:
            with self.assertRaises(httpx.ReadTimeout):
                get_model_service().complete_chat([{"role": "user", "content": "hi"}], config=_CFG)
        self.assertEqual(post.call_count, 1)
        sleep.assert_not_called()

    def test_complete_chat_retries_zero_is_single_shot(self) -> None:
        with patch("personai.providers.requests.time.sleep") as sleep, patch(
            "personai.providers.requests._post",
            side_effect=httpx.ConnectError("refused"),
        ) as post:
            with self.assertRaises(httpx.ConnectError):
                get_model_service().complete_chat([{"role": "user", "content": "hi"}], config=_CFG, retries=0)
        self.assertEqual(post.call_count, 1)
        sleep.assert_not_called()

    def test_stream_chat_retries_connect_error_before_any_delta(self) -> None:
        deltas: list[str] = []
        with patch("personai.providers.requests.time.sleep") as sleep, patch(
            "personai.providers.requests._stream",
            side_effect=[httpx.ConnectError("refused"), _FakeStream(_GOOD_STREAM_CHUNKS)],
        ) as stream:
            full = get_model_service().stream_chat(
                [{"role": "user", "content": "hi"}], config=_CFG, on_delta=deltas.append
            )
        self.assertEqual(full, "你好")
        self.assertEqual(deltas, ["你", "好"])
        self.assertEqual(stream.call_count, 2)
        # 一次退避,切片总时长 0.5s
        self.assertAlmostEqual(
            sum(c.args[0] for c in sleep.call_args_list), 0.5, places=6
        )

    def test_stream_chat_does_not_retry_after_producing_output(self) -> None:
        # 已回调过 on_delta 后即便碰到可重试错误也不重试,避免重复产出
        raising = _RaisingStream(
            ['data: {"choices":[{"delta":{"content":"a"}}]}\n'],
            httpx.ConnectError("mid-stream"),
        )
        deltas: list[str] = []
        with patch("personai.providers.requests.time.sleep") as sleep, patch(
            "personai.providers.requests._stream",
            side_effect=[raising, _FakeStream(_GOOD_STREAM_CHUNKS)],
        ) as stream:
            with self.assertRaises(httpx.ConnectError):
                get_model_service().stream_chat(
                    [{"role": "user", "content": "hi"}], config=_CFG, on_delta=deltas.append
                )
        self.assertEqual(deltas, ["a"])       # 已产出的保留
        self.assertEqual(stream.call_count, 1)  # 没有第二次尝试
        sleep.assert_not_called()

    def test_stream_chat_reuses_request_payload_across_retries(self) -> None:
        # 回归:内层 SSE 变量曾名为 payload,会覆盖请求体;重试时第二次请求必须仍带完整 body
        with patch("personai.providers.requests.time.sleep"), patch(
            "personai.providers.requests._stream",
            side_effect=[httpx.ConnectError("x"), _FakeStream(_GOOD_STREAM_CHUNKS)],
        ) as stream:
            get_model_service().stream_chat([{"role": "user", "content": "hi"}], config=_CFG)
        second_call_json = stream.call_args_list[1].kwargs["json"]
        self.assertEqual(second_call_json["model"], "model-x")
        self.assertTrue(second_call_json["stream"])
        self.assertEqual(second_call_json["messages"], [{"role": "user", "content": "hi"}])


class CancelDuringRetryTest(ProviderTestBase):
    """取消要能打断重试:退避期间点停不该等满、更不该再开新连接。"""

    def test_complete_chat_cancel_during_backoff_raises_without_second_attempt(self) -> None:
        posts = [httpx.ConnectError("refused"), _FakeResponse(payload=_OK_PAYLOAD)]
        with patch("personai.providers.requests.time.sleep"), patch(
            "personai.providers.requests._post", side_effect=posts
        ) as post:
            with self.assertRaises(RequestCancelled):
                get_model_service().complete_chat(
                    [{"role": "user", "content": "hi"}],
                    config=_CFG,
                    should_stop=lambda: True,
                )
        self.assertEqual(post.call_count, 1)  # 本可重试成功,但取消后放弃

    def test_complete_chat_should_stop_false_does_not_block_retry(self) -> None:
        posts = [httpx.ConnectError("refused"), _FakeResponse(payload=_OK_PAYLOAD)]
        with patch("personai.providers.requests.time.sleep"), patch(
            "personai.providers.requests._post", side_effect=posts
        ) as post:
            reply = get_model_service().complete_chat(
                [{"role": "user", "content": "hi"}],
                config=_CFG,
                should_stop=lambda: False,
            )
        self.assertEqual(reply, "ok")
        self.assertEqual(post.call_count, 2)

    def test_stream_chat_cancelled_before_attempt_skips_connection(self) -> None:
        with patch("personai.providers.requests._stream") as stream:
            full = get_model_service().stream_chat(
                [{"role": "user", "content": "hi"}],
                config=_CFG,
                should_stop=lambda: True,
            )
        self.assertEqual(full, "")           # 与流中途取消的返回一致
        self.assertEqual(stream.call_count, 0)  # 完全不发请求

    def test_stream_chat_cancel_during_backoff_raises_without_reconnect(self) -> None:
        # 用被 patch 的 sleep 翻转取消标志,模拟「退避睡眠期间用户点停」
        cancelled = [False]

        def flip_on_sleep(_seconds) -> None:
            cancelled[0] = True

        with patch(
            "personai.providers.requests.time.sleep", side_effect=flip_on_sleep
        ), patch(
            "personai.providers.requests._stream",
            side_effect=[httpx.ConnectError("refused"), _FakeStream(_GOOD_STREAM_CHUNKS)],
        ) as stream:
            with self.assertRaises(RequestCancelled):
                get_model_service().stream_chat(
                    [{"role": "user", "content": "hi"}],
                    config=_CFG,
                    should_stop=lambda: cancelled[0],
                )
        self.assertEqual(stream.call_count, 1)  # 取消后没有第二次连接


class TestConnectionTest(ProviderTestBase):
    def test_missing_fields_fail_fast_without_request(self) -> None:
        ok, msg = get_model_service().test_connection(ModelConfig("", "k", "m", 0.7))
        self.assertFalse(ok)
        self.assertIn("Base URL", msg)
        ok, msg = get_model_service().test_connection(ModelConfig("http://h/v1", "k", "", 0.7))
        self.assertFalse(ok)
        self.assertIn("模型", msg)

    def test_maps_errors_to_readable_messages(self) -> None:
        cases = [
            (httpx.ConnectError("refused"), "无法连接"),
            (RuntimeError("Provider request failed: 401 x"), "鉴权失败"),
            (RuntimeError("Provider request failed: 404 x"), "404"),
        ]
        for exc, expected in cases:
            with patch("personai.providers.model_service.ModelService.complete_chat", side_effect=exc):
                ok, msg = get_model_service().test_connection(_CFG)
            self.assertFalse(ok)
            self.assertIn(expected, msg)

    def test_success_includes_reply_snippet(self) -> None:
        with patch(
            "personai.providers.model_service.ModelService.complete_chat", return_value="pong\n第二行"
        ):
            ok, msg = get_model_service().test_connection(_CFG)
        self.assertTrue(ok)
        self.assertIn("pong 第二行", msg)



class ResolveVisionModelConfigTest(unittest.TestCase):
    """视觉模型解析:app-config 优先,回退屏幕感知配置,都没配返回 None。"""

    def _patch_all(self, app_pid=None, watcher_pid=None, resolve_map=None):
        from personai.providers import model_config, requests as model_requests
        from personai.providers.model_service import get_model_service
        from unittest.mock import patch as _patch

        resolve_map = resolve_map or {}

        def fake_resolve(pid):
            return resolve_map.get(pid)

        return (
            _patch("personai.config.load_app_config",
                   return_value={"visionProviderId": app_pid} if app_pid else {}),
            _patch("personai.common.settings_store.load_vision_settings",
                   return_value={"vision_provider_id": watcher_pid}),
            _patch.object(model_config, "resolve_model_config_by_id", side_effect=fake_resolve),
        )

    def test_app_config_takes_priority(self) -> None:
        from personai.providers.model_config import ModelConfig, resolve_vision_model_config
        cfg_a = ModelConfig("http://a", "k", "vision-a", 0.7)
        cfg_b = ModelConfig("http://b", "k", "vision-b", 0.7)
        p1, p2, p3 = self._patch_all(
            app_pid="pa", watcher_pid="pb",
            resolve_map={"pa": cfg_a, "pb": cfg_b},
        )
        with p1, p2, p3:
            got = resolve_vision_model_config()
        self.assertIs(got, cfg_a)

    def test_falls_back_to_vision_watcher(self) -> None:
        from personai.providers.model_config import ModelConfig, resolve_vision_model_config
        cfg_b = ModelConfig("http://b", "k", "vision-b", 0.7)
        p1, p2, p3 = self._patch_all(watcher_pid="pb", resolve_map={"pb": cfg_b})
        with p1, p2, p3:
            got = resolve_vision_model_config()
        self.assertIs(got, cfg_b)

    def test_none_when_unconfigured(self) -> None:
        from personai.providers.model_config import resolve_vision_model_config
        p1, p2, p3 = self._patch_all()
        with p1, p2, p3:
            self.assertIsNone(resolve_vision_model_config())


if __name__ == "__main__":
    unittest.main()


class DeadlineAcrossRetriesTest(ProviderTestBase):
    def test_retry_backoff_uses_same_deadline_and_does_not_reconnect(self):
        import time
        for target, invoke in (('_post', get_model_service().complete_chat), ('_stream', get_model_service().stream_chat)):
            with self.subTest(target=target):
                start = time.monotonic()
                with patch('personai.providers.requests.' + target, side_effect=httpx.ConnectError('refused')) as request:
                    with self.assertRaises(RequestDeadlineExceeded):
                        invoke([{'role': 'user', 'content': 'test'}], config=_CFG, timeout=.12)
                self.assertEqual(request.call_count, 1)
                self.assertLess(time.monotonic() - start, .5)


class ConnectErrorDiagnosticsTest(ProviderTestBase):
    """连接失败必须留下可诊断的消息。

    线上真实故障：httpx 连接类异常 str() 为空串，日志只留「重试:%s」后面
    什么都没有，异常走到 Agent 层被兜底成 "runtime failed"，UI 再翻译成
    「Agent 运行环境当前不可用」——把网络故障说成运行环境故障。
    """

    def test_describe_error_keeps_type_name_when_message_empty(self) -> None:
        from personai.providers.requests import describe_error

        self.assertEqual(describe_error(httpx.ConnectError("")), "ConnectError(无错误消息)")
        self.assertEqual(describe_error(httpx.ConnectError("refused")), "ConnectError: refused")

    def test_exhausted_retries_produce_non_empty_message(self) -> None:
        for invoke in (get_model_service().complete_chat, get_model_service().stream_chat):
            with self.subTest(invoke=invoke.__name__):
                with patch("personai.providers.requests.time.sleep"), patch(
                    "personai.providers.requests._post",
                    side_effect=httpx.ConnectError(""),
                ), patch(
                    "personai.providers.requests._stream",
                    side_effect=httpx.ConnectError(""),
                ):
                    with self.assertRaises(httpx.ConnectError) as ctx:
                        invoke([{"role": "user", "content": "hi"}], config=_CFG)
                message = str(ctx.exception)
                self.assertTrue(message.strip(), "连接失败不能留下空异常消息")
                self.assertIn("ConnectError", message)
                self.assertIn("base_url", message)

    def test_exception_type_is_preserved_for_callers(self) -> None:
        # 上游可能按 httpx 类型捕获，修饰消息不能换成别的异常类型
        with patch("personai.providers.requests.time.sleep"), patch(
            "personai.providers.requests._post",
            side_effect=httpx.ConnectTimeout(""),
        ):
            with self.assertRaises(httpx.ConnectTimeout):
                get_model_service().complete_chat([{"role": "user", "content": "hi"}], config=_CFG, retries=0)


class SafeHTTPFailureTest(ProviderTestBase):
    def test_complete_exposes_http_category_without_upstream_html(self):
        from personai.providers.provider_protocols import ProviderHTTPError
        from personai.providers.model_service import get_model_service
        body = '<html>Cloudflare Tunnel Error 1033 secret-marker https://private.invalid</html>'
        with patch('personai.providers.requests._post',
                   return_value=_FakeResponse(status_code=530, text=body)) as post:
            with self.assertRaises(ProviderHTTPError) as raised:
                get_model_service().complete_chat_result([{'role': 'user', 'content': 'hello'}], config=_CFG)
        self.assertEqual(raised.exception.status_code, 530)
        self.assertIn('1033', str(raised.exception))
        self.assertNotIn('secret-marker', str(raised.exception))
        self.assertNotIn('<html>', str(raised.exception))
        post.assert_called_once()

    def test_stream_exposes_same_typed_failure_without_retry(self):
        from personai.providers.provider_protocols import ProviderHTTPError
        with patch('personai.providers.requests._stream',
                   return_value=_FakeStream([], status_code=502)) as stream:
            with self.assertRaises(ProviderHTTPError) as raised:
                get_model_service().stream_chat([{'role': 'user', 'content': 'hello'}], config=_CFG)
        self.assertEqual(raised.exception.status_code, 502)
        self.assertNotIn('error body', str(raised.exception))
        stream.assert_called_once()
