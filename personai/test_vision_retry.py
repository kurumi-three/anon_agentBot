"""Exercise failure/recovery without screenshots, network or real waits."""
import os
import unittest
from unittest.mock import Mock, patch
import httpx

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from personai.vision_retry import classify_vision_error, vision_retry_delay
from personai.services.vision_watcher_service import VisionWatcherService


def http_error(status):
    request = httpx.Request("POST", "https://example.invalid/private?key=secret")
    return httpx.HTTPStatusError("secret response body", request=request,
        response=httpx.Response(status, request=request))


class VisionRetryTests(unittest.TestCase):
    def test_wrapped_http_errors_are_classified_without_secret_text(self):
        for status, expected in ((400, "configuration"), (401, "authentication"),
                (403, "authentication"), (404, "configuration"), (429, "rate_limit"), (503, "server")):
            with self.subTest(status=status):
                wrapped = RuntimeError("API failed with secret")
                wrapped.__context__ = http_error(status)
                category, message = classify_vision_error(wrapped)
                self.assertEqual(category, expected)
                self.assertIn(str(status), message)
                self.assertNotIn("secret", message)
                self.assertNotIn("example.invalid", message)

    def test_timeout_network_and_unknown(self):
        self.assertEqual(classify_vision_error(httpx.ReadTimeout("secret"))[0], "timeout")
        self.assertEqual(classify_vision_error(httpx.ConnectError("secret"))[0], "network")
        self.assertEqual(classify_vision_error(ValueError("secret"))[0], "analysis")

    def test_exponential_delay_capped_and_not_faster_than_normal(self):
        self.assertEqual([vision_retry_delay(12, n, "configuration") for n in range(1, 7)],
            [60, 120, 240, 480, 600, 600])
        self.assertEqual(vision_retry_delay(12, 1, "timeout"), 30)
        self.assertEqual(vision_retry_delay(90, 1, "timeout"), 90)
        self.assertEqual(vision_retry_delay(12, 10000, "server"), 600)

    def _exercise(self, outcomes, waits, *, missing=False, stop_on_request=False):
        service = VisionWatcherService()
        stop = Mock()
        stopped = [False]
        stop.is_set.side_effect = lambda: stopped[0]
        service._stop_event = stop
        capture = Mock()
        capture.has_significant_change.return_value = False  # failure must bypass unchanged filter
        capture.has_significant_change.side_effect = [True] + [False] * 10
        provider = {"baseUrl": "https://example.invalid", "apiKey": "secret", "model": "vision"}
        statuses = []
        counts = []
        delays = []
        def wait(delay):
            counts.append(capture.capture_primary_monitor.call_count)
            delays.append(delay)
            if len(delays) >= waits:
                stopped[0] = True
        stop.wait.side_effect = wait
        def summarize(*args):
            if stop_on_request:
                stopped[0] = True
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        with patch("sidecar.vision_watcher.capture.ScreenCapture", return_value=capture), patch(
            "sidecar.vision_watcher.summarize.load_model_providers", return_value=[provider]
        ), patch("sidecar.vision_watcher.summarize.find_vision_provider",
            side_effect=ValueError("secret") if missing else None, return_value=provider
        ), patch("sidecar.vision_watcher.summarize.generate_summary", side_effect=summarize) as api, patch.object(
            service, "_write_status", side_effect=lambda **kw: statuses.append(kw)
        ), patch.object(service, "_write_context") as context, patch.object(service, "_resolve_ocr") as ocr:
            service._run({"interval_seconds": 12}, stop)
        return delays, counts, statuses, api, context, ocr

    def test_400_backoff_retries_unchanged_image_then_recovers(self):
        delays, counts, statuses, api, context, ocr = self._exercise(
            [http_error(400), http_error(400), "recovered"], 3)
        self.assertEqual(delays, [60, 120, 12])
        self.assertEqual(counts, [1, 2, 3])
        self.assertEqual(api.call_count, 3)
        context.assert_called_once_with("recovered", confidence=0.8)
        self.assertEqual(statuses[0]["consecutiveFailures"], 1)
        self.assertEqual(statuses[1]["consecutiveFailures"], 2)
        self.assertIsNone(statuses[2]["lastError"])
        self.assertIsNone(statuses[2]["nextRetryAt"])
        self.assertEqual(statuses[2]["consecutiveFailures"], 0)
        ocr.assert_not_called()

    def test_missing_configuration_backs_off_without_capture_or_ocr(self):
        delays, counts, statuses, api, context, ocr = self._exercise([], 2, missing=True)
        self.assertEqual(delays, [60, 120])
        self.assertEqual(counts, [0, 0])
        self.assertEqual(statuses[0]["errorCategory"], "configuration")
        api.assert_not_called()
        context.assert_not_called()
        ocr.assert_not_called()

    def test_cancelled_request_does_not_publish_late_error_or_result(self):
        for outcome in (http_error(400), "late summary"):
            delays, counts, statuses, api, context, ocr = self._exercise(
                [outcome], 1, stop_on_request=True)
            self.assertEqual(delays, [])
            self.assertFalse(any(s.get("lastError") for s in statuses))
            context.assert_not_called()

    def test_diagnostics_distinguishes_configuration_backoff_pause_and_disabled(self):
        from personai.diagnostics_page import _status_from_vision
        runtime = {"running": True, "lastError": "problem", "nextRetryAt": "later",
            "errorCategory": "configuration"}
        state = {"enabled": True, "runtime": runtime}
        self.assertEqual(_status_from_vision(state)[0], "请检查模型配置")
        runtime["errorCategory"] = "timeout"
        self.assertEqual(_status_from_vision(state)[0], "等待重试")
        runtime["paused"] = True
        self.assertEqual(_status_from_vision(state)[0], "暂停")
        state["enabled"] = False
        self.assertEqual(_status_from_vision(state)[0], "未启用")

    def test_pause_prevents_capture_even_with_pending_retry(self):
        service = VisionWatcherService()
        service._paused.set()
        stop = Mock()
        stop.is_set.side_effect = [False, True]
        with patch("sidecar.vision_watcher.capture.ScreenCapture") as capture, patch.object(
            service, "_write_status"
        ), patch("sidecar.vision_watcher.summarize.generate_summary") as api:
            service._run({"interval_seconds": 12}, stop)
        stop.wait.assert_called_once_with(1.0)
        capture.return_value.capture_primary_monitor.assert_not_called()
        api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
