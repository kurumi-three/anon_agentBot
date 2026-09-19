"""OCR 服务的解析与加载测试：不碰真实引擎，构造两代返回结构直接喂进去。"""
from __future__ import annotations

import sys
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from personai.automation import ocr_service
from personai.automation.ocr_service import OCRService, parse_ocr_output


class ParseOutputTest(unittest.TestCase):
    def test_v3_output_object(self) -> None:
        raw = SimpleNamespace(
            boxes=[
                [[578.1, 1071.8], [620.4, 1071.8], [620.4, 1098.5], [578.1, 1098.5]],
                [[10, 10], [50, 10], [50, 30], [10, 30]],
            ],
            txts=("REC", "  "),
            scores=(1.0, 0.9),
            elapse=[0.1, 0.0, 0.2],
        )
        results = parse_ocr_output(raw)
        self.assertEqual([r.text for r in results], ["REC"])
        self.assertEqual(results[0].bbox, (578, 1071, 42, 27))
        self.assertEqual(results[0].confidence, 1.0)

    def test_v3_empty_output_has_none_fields(self) -> None:
        raw = SimpleNamespace(boxes=None, txts=None, scores=None, elapse=None)
        self.assertEqual(parse_ocr_output(raw), [])

    def test_v1_list_with_string_scores(self) -> None:
        raw = [
            [[[504.0, 490.0], [641.0, 490.0], [641.0, 507.0], [504.0, 507.0]], "galgame", "0.8968"],
            [[[0, 0], [1, 0], [1, 1], [0, 1]], "", "0.5"],
            "junk",
        ]
        results = parse_ocr_output(raw)
        self.assertEqual([r.text for r in results], ["galgame"])
        self.assertEqual(results[0].bbox, (504, 490, 137, 17))
        self.assertAlmostEqual(results[0].confidence, 0.8968)

    def test_none_and_garbage_are_empty(self) -> None:
        for raw in (None, [], 42, {"rec_texts": ["旧 paddle 结构"]}):
            with self.subTest(raw=raw):
                self.assertEqual(parse_ocr_output(raw), [])


class LoadTest(unittest.TestCase):
    def setUp(self) -> None:
        ocr_service.reset_ocr_service_for_tests()

    def test_prefers_rapidocr_v3_with_thread_limits(self) -> None:
        supplied: dict = {}

        class FakeOCR:
            def __init__(self, config_path=None, params=None) -> None:
                supplied.update(params or {})

            def __call__(self, img):
                return SimpleNamespace(boxes=None, txts=None, scores=None)

        module = ModuleType("rapidocr")
        module.RapidOCR = FakeOCR
        with patch.dict(sys.modules, {"rapidocr": module}):
            service = OCRService()
            self.assertTrue(service._ensure_loaded())
            self.assertEqual(service.extract_text("x.png"), [])
        self.assertEqual(supplied["EngineConfig.onnxruntime.intra_op_num_threads"], 2)
        self.assertFalse(supplied["Global.use_cls"])

    def test_falls_back_to_legacy_package_and_unwraps_tuple(self) -> None:
        class FakeLegacy:
            def __init__(self, **kwargs) -> None:
                self.kwargs = kwargs

            def __call__(self, img):
                return ([[[[0, 0], [10, 0], [10, 5], [0, 5]], "hi", "0.7"]], [0.1, 0.0, 0.1])

        legacy = ModuleType("rapidocr_onnxruntime")
        legacy.RapidOCR = FakeLegacy
        with patch.dict(sys.modules, {"rapidocr": None, "rapidocr_onnxruntime": legacy}):
            service = OCRService()
            results = service.extract_text("x.png")
        self.assertEqual([(r.text, r.bbox) for r in results], [("hi", (0, 0, 10, 5))])

    def test_missing_package_marks_load_failed_once(self) -> None:
        with patch.dict(sys.modules, {"rapidocr": None, "rapidocr_onnxruntime": None}):
            service = OCRService()
            self.assertFalse(service._ensure_loaded())
            self.assertTrue(service.load_failed)
            self.assertEqual(service.extract_text("x.png"), [])


if __name__ == "__main__":
    unittest.main()
