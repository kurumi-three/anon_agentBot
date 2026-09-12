"""VisionWatcherService 生命周期单测:restart 不得复活阻塞中的旧线程。

背景:stop() 只 join 2s,而 vision HTTP 调用最长 ~30s。修复前 stop/start
复用同一个 _stop_event(stop set → start clear),阻塞中的旧线程醒来看到
「未停止」→ 与新线程并行截图。修复后每代线程持有自己的 Event:旧线程
攥着的旧旗保持 set,醒来必退。

用 stub _run 模拟阻塞(不 import mss/不发 HTTP),patch sidecar 配置。
"""
from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from personai.services.vision_watcher_service import VisionWatcherService  # noqa: E402

_CFG = {"vision_watcher": {"enabled": True, "interval_seconds": 30}}


class VisionRestartTests(unittest.TestCase):
    def setUp(self) -> None:
        self._old_dir = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name

    def tearDown(self) -> None:
        if self._old_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_dir
        self._tmp.cleanup()

    def test_restart_gives_new_event_and_old_thread_stays_stopped(self) -> None:
        svc = VisionWatcherService()
        events_seen: list[threading.Event] = []
        blocker = threading.Event()  # 模拟卡在 HTTP:无视 stop,等外部放行
        exited = threading.Event()

        def stub_run(cfg: dict, stop_event: threading.Event) -> None:
            events_seen.append(stop_event)
            if len(events_seen) == 1:
                blocker.wait(10.0)  # 第一代:装作阻塞在 30s HTTP 里
                # 醒来后照抄真实 _run 的循环判定
                if stop_event.is_set():
                    exited.set()
                    return
            else:
                stop_event.wait(10.0)  # 第二代:正常等停止

        svc._run = stub_run  # type: ignore[method-assign]
        with patch(
            "sidecar.vision_watcher.config.load_config", return_value=_CFG
        ):
            svc.start()
            self.assertEqual(len(events_seen), 1)
            first_event = svc._stop_event
            self.assertIs(events_seen[0], first_event)

            t0 = time.monotonic()
            svc.stop()  # join(2.0) 等不到阻塞线程,超时放手
            self.assertGreaterEqual(time.monotonic() - t0, 1.9)
            self.assertTrue(first_event.is_set())

            svc.start()  # restart 的后半段
            second_event = svc._stop_event

        # 核心断言:两代 Event 是不同对象;旧旗保持 set,新旗未 set
        self.assertIsNot(second_event, first_event)
        self.assertTrue(first_event.is_set(), "旧线程的停止旗不许被 clear")
        self.assertFalse(second_event.is_set())

        # 放行「HTTP」:旧线程醒来看到自己的旗已 set → 退出而非复活
        blocker.set()
        self.assertTrue(exited.wait(2.0), "旧线程醒来后没有按停止旗退出")

        svc.stop()  # 收尾第二代

    def test_stop_then_start_from_clean_state(self) -> None:
        svc = VisionWatcherService()
        started = threading.Event()

        def stub_run(cfg: dict, stop_event: threading.Event) -> None:
            started.set()
            stop_event.wait(10.0)

        svc._run = stub_run  # type: ignore[method-assign]
        with patch(
            "sidecar.vision_watcher.config.load_config", return_value=_CFG
        ):
            svc.start()
            self.assertTrue(started.wait(2.0))
            svc.stop()
        self.assertIsNone(svc._thread)


if __name__ == "__main__":
    unittest.main()


class _R:
    def __init__(self, text: str, conf: float = 0.9, bbox=(0, 0, 10, 10)) -> None:
        self.text = text
        self.confidence = conf
        self.bbox = bbox


class ComposeOcrSummaryTests(unittest.TestCase):
    """OCR 摘要拼装:vision 模型缺席时屏幕感知的降级输出。"""

    def test_reading_order_top_then_left(self) -> None:
        from personai.services.vision_watcher_service import compose_ocr_summary

        results = [
            _R("第三", bbox=(0, 200, 10, 10)),
            _R("第一", bbox=(50, 10, 10, 10)),
            _R("第二", bbox=(300, 10, 10, 10)),
        ]
        summary = compose_ocr_summary(results)
        self.assertIn("第一 / 第二 / 第三", summary)
        self.assertTrue(summary.startswith("[屏幕文字·OCR 摘录]"))

    def test_dedup_and_noise_dropped(self) -> None:
        from personai.services.vision_watcher_service import compose_ocr_summary

        results = [_R("确定"), _R("确定"), _R("X"), _R("保存文件")]
        summary = compose_ocr_summary(results)
        self.assertEqual(summary.count("确定"), 1)
        self.assertNotIn(" X", summary)
        self.assertIn("保存文件", summary)

    def test_truncated_to_max_chars(self) -> None:
        from personai.services.vision_watcher_service import compose_ocr_summary

        results = [_R(f"这是第{i}行文字内容", bbox=(0, i * 10, 10, 10)) for i in range(60)]
        summary = compose_ocr_summary(results, max_chars=100)
        self.assertLessEqual(len(summary) - len("[屏幕文字·OCR 摘录] "), 100)
        self.assertTrue(summary.endswith("…"))

    def test_empty_results_give_empty_summary(self) -> None:
        from personai.services.vision_watcher_service import compose_ocr_summary

        self.assertEqual(compose_ocr_summary([]), "")


class ResolveOcrTests(unittest.TestCase):
    def test_returns_service_when_loaded(self) -> None:
        from unittest.mock import patch

        from personai.automation import ocr_service as ocr_mod
        from personai.services.vision_watcher_service import VisionWatcherService

        class _Svc:
            load_failed = False

        with patch.object(ocr_mod, "get_ocr_service", return_value=_Svc()):
            self.assertIsNotNone(VisionWatcherService._resolve_ocr())

    def test_returns_none_when_load_failed(self) -> None:
        from unittest.mock import patch

        from personai.automation import ocr_service as ocr_mod
        from personai.services.vision_watcher_service import VisionWatcherService

        class _Svc:
            load_failed = True

        with patch.object(ocr_mod, "get_ocr_service", return_value=_Svc()):
            self.assertIsNone(VisionWatcherService._resolve_ocr())


class ProviderUsabilityTests(unittest.TestCase):
    """provider「找得到」不等于「能用」:缺 apiKey 必须提前判定,否则降级分支进不去。"""

    def test_missing_api_key_is_reported(self) -> None:
        from sidecar.vision_watcher.summarize import provider_missing_fields

        provider = {"baseUrl": "https://x/v1", "model": "gpt-4o", "apiKey": ""}
        self.assertEqual(provider_missing_fields(provider), ["apiKey"])

    def test_complete_provider_has_no_missing_fields(self) -> None:
        from sidecar.vision_watcher.summarize import provider_missing_fields

        provider = {"baseUrl": "https://x/v1", "model": "gpt-4o", "apiKey": "k"}
        self.assertEqual(provider_missing_fields(provider), [])

    def test_blank_strings_count_as_missing(self) -> None:
        from sidecar.vision_watcher.summarize import provider_missing_fields

        provider = {"baseUrl": "  ", "model": "", "apiKey": "   "}
        self.assertEqual(
            provider_missing_fields(provider), ["baseUrl", "apiKey", "model"]
        )

    def test_generate_summary_still_guards(self) -> None:
        # 前置检查是给调用方降级用的,函数自身仍要自保
        from sidecar.vision_watcher.summarize import generate_summary

        with self.assertRaises(ValueError) as ctx:
            generate_summary("data", {"baseUrl": "https://x/v1", "model": "m"})
        self.assertIn("apiKey", str(ctx.exception))


class VisionOcrFallbackTests(unittest.TestCase):
    """缺 apiKey 的 provider 应当触发 OCR 降级,而不是每轮原地报错。"""

    def setUp(self) -> None:
        self._old_dir = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name

    def tearDown(self) -> None:
        if self._old_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_dir
        self._tmp.cleanup()

    def test_keyless_provider_routes_to_ocr(self) -> None:
        import sys
        import types

        service = VisionWatcherService()
        stop = threading.Event()

        summaries: list[str] = []
        ocr_used = threading.Event()

        class _FakeOcr:
            def extract_text(self, img, min_confidence=0.5):
                ocr_used.set()
                stop.set()  # 验证到降级即收工,别真的循环下去
                return []

        class _FakeCapturer:
            def capture_primary_monitor(self):
                return object()

            def has_significant_change(self, img, threshold):
                return True

            def resize_for_api(self, img, size):
                return img

            def image_to_base64(self, img, format="JPEG"):
                return "b64"

        # sidecar 模块在工作线程里 import,这里塞假的进 sys.modules
        capture_mod = types.ModuleType("sidecar.vision_watcher.capture")
        capture_mod.ScreenCapture = _FakeCapturer
        summarize_mod = types.ModuleType("sidecar.vision_watcher.summarize")
        summarize_mod.load_model_providers = lambda: [
            {"id": "a", "enabled": True, "baseUrl": "https://x/v1", "model": "m", "apiKey": ""}
        ]
        summarize_mod.find_vision_provider = lambda providers, pid=None: providers[0]

        def _boom(*a, **k):
            summaries.append("vision-called")
            raise ValueError("Provider 缺少 apiKey")

        summarize_mod.generate_summary = _boom
        from sidecar.vision_watcher.summarize import provider_missing_fields

        summarize_mod.provider_missing_fields = provider_missing_fields

        old = {
            k: sys.modules.get(k)
            for k in ("sidecar.vision_watcher.capture", "sidecar.vision_watcher.summarize")
        }
        sys.modules["sidecar.vision_watcher.capture"] = capture_mod
        sys.modules["sidecar.vision_watcher.summarize"] = summarize_mod
        try:
            with patch.object(VisionWatcherService, "_resolve_ocr", staticmethod(lambda: _FakeOcr())):
                service._run({"interval_seconds": 0.01, "ocr_fallback_enabled": True}, stop)
        finally:
            for k, v in old.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v

        self.assertTrue(ocr_used.is_set(), "缺 apiKey 时应改用本地 OCR")
        self.assertEqual(summaries, [], "不该再去调 vision API")

    def test_provider_with_key_uses_vision_and_never_loads_ocr(self) -> None:
        """配好密钥就该走 vision:OCR 是降级路径,不许顺手把 PaddleOCR 拖起来。

        密钥存在 DPAPI 里、不落明文 JSON,所以 load_model_providers 必须灌回
        apiKey。否则每轮误判「缺 apiKey」→ 启动时加载 OCR 模型,桌宠卡在开机。
        """
        import sys
        import types

        service = VisionWatcherService()
        stop = threading.Event()

        vision_calls: list[str] = []
        ocr_resolved = threading.Event()

        class _FakeCapturer:
            def capture_primary_monitor(self):
                return object()

            def has_significant_change(self, img, threshold):
                return True

            def resize_for_api(self, img, size):
                return img

            def image_to_base64(self, img, format="JPEG"):
                return "b64"

        capture_mod = types.ModuleType("sidecar.vision_watcher.capture")
        capture_mod.ScreenCapture = _FakeCapturer
        summarize_mod = types.ModuleType("sidecar.vision_watcher.summarize")
        summarize_mod.load_model_providers = lambda: [
            {
                "id": "a",
                "enabled": True,
                "baseUrl": "https://x/v1",
                "model": "gpt-4o",
                "apiKey": "sk-stored",  # 已由安全存储灌回
            }
        ]
        summarize_mod.find_vision_provider = lambda providers, pid=None: providers[0]

        def _summarize(base64_image, provider):
            vision_calls.append(str(provider.get("id")))
            stop.set()  # 验证到走了 vision 即收工
            return "在写代码"

        summarize_mod.generate_summary = _summarize
        from sidecar.vision_watcher.summarize import provider_missing_fields

        summarize_mod.provider_missing_fields = provider_missing_fields

        def _resolve_ocr_spy():
            ocr_resolved.set()
            return None

        old = {
            k: sys.modules.get(k)
            for k in ("sidecar.vision_watcher.capture", "sidecar.vision_watcher.summarize")
        }
        sys.modules["sidecar.vision_watcher.capture"] = capture_mod
        sys.modules["sidecar.vision_watcher.summarize"] = summarize_mod
        try:
            with patch.object(
                VisionWatcherService, "_resolve_ocr", staticmethod(_resolve_ocr_spy)
            ):
                service._run({"interval_seconds": 0.01}, stop)
        finally:
            for k, v in old.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v

        self.assertEqual(vision_calls, ["a"], "配好密钥就该调 vision API")
        self.assertFalse(ocr_resolved.is_set(), "vision 可用时不许碰 OCR")
