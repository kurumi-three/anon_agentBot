"""capture.py 变化检测逻辑的单元测试。

用标准库 unittest，无需 pytest。运行：
    python -m unittest sidecar.vision_watcher.test_capture -v

只测纯逻辑（_downsample_pixels / change_ratio / has_significant_change 的阈值行为），
不触达真实屏幕捕获（绕过 mss 初始化）。
"""

import unittest
from PIL import Image

from sidecar.vision_watcher.capture import ScreenCapture


def solid_l_image(gray: int) -> Image.Image:
    """生成指定灰度的 64x64 图。"""
    return Image.new("L", (64, 64), gray)


class ChangeRatioTest(unittest.TestCase):
    def test_identical_pixels_zero_ratio(self):
        pixels = [128] * 4
        self.assertEqual(ScreenCapture.change_ratio(pixels, pixels), 0.0)

    def test_inverted_pixels_full_ratio(self):
        a = [0, 0, 0, 0]
        b = [255, 255, 255, 255]
        self.assertAlmostEqual(ScreenCapture.change_ratio(a, b), 1.0)

    def test_known_difference(self):
        # 全部像素差 20，比率 = 20 / 255 ≈ 0.0784
        a = [100] * 4
        b = [120] * 4
        self.assertAlmostEqual(ScreenCapture.change_ratio(a, b), 20 / 255, places=4)

    def test_mismatched_length_treated_as_full_change(self):
        self.assertEqual(ScreenCapture.change_ratio([0, 0], [0, 0, 0]), 1.0)


class HasSignificantChangeTest(unittest.TestCase):
    def _bare_capture(self) -> ScreenCapture:
        # 绕过 __init__（mss 初始化），只装变化检测需要的字段
        cap = ScreenCapture.__new__(ScreenCapture)
        cap.last_pixels = None
        return cap

    def test_first_frame_always_significant(self):
        cap = self._bare_capture()
        self.assertTrue(cap.has_significant_change(solid_l_image(128)))

    def test_identical_frame_not_significant(self):
        cap = self._bare_capture()
        cap.has_significant_change(solid_l_image(128))  # 首帧 prime
        self.assertFalse(cap.has_significant_change(solid_l_image(128)))

    def test_tiny_change_below_threshold_is_skipped(self):
        cap = self._bare_capture()
        cap.has_significant_change(solid_l_image(128))
        # 128 → 132，比率 ≈ 4/255 ≈ 0.0157 < 0.05
        self.assertFalse(cap.has_significant_change(solid_l_image(132), threshold=0.05))

    def test_large_change_above_threshold_is_detected(self):
        cap = self._bare_capture()
        cap.has_significant_change(solid_l_image(128))
        # 128 → 200，比率 ≈ 72/255 ≈ 0.282 > 0.05
        self.assertTrue(cap.has_significant_change(solid_l_image(200), threshold=0.05))

    def test_higher_threshold_is_more_picky(self):
        # 同样的 20 灰度差（比率 ≈ 0.078）
        cap_low = self._bare_capture()
        cap_low.has_significant_change(solid_l_image(128))
        self.assertTrue(cap_low.has_significant_change(solid_l_image(148), threshold=0.05))

        cap_high = self._bare_capture()
        cap_high.has_significant_change(solid_l_image(128))
        self.assertFalse(cap_high.has_significant_change(solid_l_image(148), threshold=0.1))

    def test_threshold_plumbed_through_capture_and_encode(self):
        cap = ScreenCapture.__new__(ScreenCapture)
        cap.last_pixels = None
        cap.sct = None
        cap.capture_primary_monitor = lambda: solid_l_image(128)  # type: ignore[assignment]
        cap.resize_for_api = lambda img, max_size=1024: img  # type: ignore[assignment]

        _out1, changed1 = cap.capture_and_encode(threshold=0.05)
        self.assertTrue(changed1)  # 首帧
        _out2, changed2 = cap.capture_and_encode(threshold=0.05)  # 相同帧
        self.assertFalse(changed2)


if __name__ == "__main__":
    unittest.main()
