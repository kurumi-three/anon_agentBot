"""Resource protections without real microphones, screenshots or model loading."""
import os
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from personai import speech_input as si
from personai.resource_monitor import ResourceMonitor
from personai.services.vision_watcher_service import VisionWatcherService


class PerformanceGuardTests(unittest.TestCase):
    def test_pcm_conversion_runs_on_worker_thread(self):
        delivered = threading.Event()
        conversions = []
        stream = Mock()
        stream.accept_waveform.side_effect = lambda *args: delivered.set()
        spotter = Mock()
        spotter.is_ready.return_value = False
        def convert(*args):
            conversions.append(threading.get_ident())
            return b"\x00\x00" * 320
        with patch.object(si, "pcm_to_mono16", side_effect=convert):
            worker = si._KwsDecodeWorker(spotter, stream, 1, Mock(), Mock())
            try:
                worker.put_pcm(b"audio", "int16", 1, 16000)
                self.assertTrue(delivered.wait(2))
                self.assertNotEqual(conversions, [threading.get_ident()])
                self.assertEqual(len(conversions), 1)
                self.assertEqual(stream.accept_waveform.call_args.args[0], 16000)
            finally:
                worker.stop()

    def test_main_thread_only_queues_raw_audio(self):
        worker = Mock()
        fmt = Mock()
        fmt.channelCount.return_value = 1
        fmt.sampleRate.return_value = 16000
        target = SimpleNamespace(_format=fmt, _kws_worker=worker,
            _kws_audio_buf=bytearray(), _last_kws_feed_at=0.0, _arm_gen=1,
            _on_kws_error=Mock())
        with patch.object(si, "pcm_to_mono16") as convert, patch.object(
            si, "_qt_sample_format_name", return_value="int16"
        ), patch.object(si.time, "monotonic", return_value=1.0):
            si.SpeechInput._feed_kws(target, b"audio")
        convert.assert_not_called()
        worker.put_pcm.assert_called_once_with(b"audio", "int16", 1, 16000)
        target._on_kws_error.assert_not_called()

    def test_resource_warnings_are_throttled_and_recovery_reported(self):
        monitor = ResourceMonitor()
        with patch("personai.resource_monitor._log") as log:
            for now in (0, 5, 10, 59, 60):
                monitor._report(900, 1000, 88, now)
            self.assertEqual(log.warning.call_count, 2)
            monitor._report(1, 100, 10, 65)
            monitor._report(1, 100, 10, 70)
            self.assertEqual(log.info.call_count, 1)
            monitor._report(900, 1000, 88, 75)
            self.assertEqual(log.warning.call_count, 3)

    def test_conversion_failure_reports_generation(self):
        failed = threading.Event()
        error = Mock(side_effect=lambda *args: failed.set())
        stream = Mock()
        with patch.object(si, "pcm_to_mono16", side_effect=ValueError("bad audio")):
            worker = si._KwsDecodeWorker(Mock(), stream, 7, Mock(), error)
            try:
                worker.put_pcm(b"audio", "int16", 1, 16000)
                self.assertTrue(failed.wait(2))
                error.assert_called_once_with("bad audio", 7)
                stream.accept_waveform.assert_not_called()
            finally:
                worker.stop()

    def test_audio_queue_remains_bounded_under_load(self):
        entered = threading.Event()
        release = threading.Event()
        def convert(*args):
            entered.set()
            release.wait(2)
            return b"\x00\x00"
        spotter = Mock()
        spotter.is_ready.return_value = False
        with patch.object(si, "pcm_to_mono16", side_effect=convert):
            worker = si._KwsDecodeWorker(spotter, Mock(), 1, Mock(), Mock())
            try:
                worker.put_pcm(b"audio", "int16", 1, 16000)
                self.assertTrue(entered.wait(2))
                for _ in range(30):
                    worker.put_pcm(b"audio", "int16", 1, 16000)
                self.assertLessEqual(worker._queue.qsize(), 6)
            finally:
                release.set()
                worker.stop()

    def test_ocr_constructor_limits_cpu_threads_without_loading_models(self):
        import sys
        from types import ModuleType
        from personai.automation.ocr_service import OCRService
        module = ModuleType("rapidocr")
        supplied = {}
        class FakeOCR:
            def __init__(self, config_path=None, params=None):
                supplied.update(params or {})
        module.RapidOCR = FakeOCR
        with patch.dict(sys.modules, {"rapidocr": module}):
            self.assertTrue(OCRService()._ensure_loaded())
        self.assertEqual(supplied.get("EngineConfig.onnxruntime.intra_op_num_threads"), 2)
        self.assertEqual(supplied.get("Global.use_cls"), False)

    def test_missing_provider_never_loads_ocr_by_default(self):
        # Exercise both explicit invalid selection and automatic selection.
        for provider_id in (None, "missing"):
            with self.subTest(provider_id=provider_id):
                service = VisionWatcherService()
                stop = threading.Event()
                with patch("sidecar.vision_watcher.capture.ScreenCapture") as capture, patch(
                    "sidecar.vision_watcher.summarize.load_model_providers", return_value=[]
                ), patch("sidecar.vision_watcher.summarize.find_vision_provider",
                    side_effect=ValueError("missing")
                ), patch.object(service, "_resolve_ocr") as ocr, patch.object(
                    service, "_write_status", side_effect=lambda **kw: stop.set()
                ):
                    service._run({"vision_provider_id": provider_id}, stop)
                ocr.assert_not_called()
                capture.return_value.capture_primary_monitor.assert_not_called()


if __name__ == "__main__":
    unittest.main()
