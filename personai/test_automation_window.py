"""window_control 的安全校验与 screen_capture 的区域裁剪测试。

重点是 verify_click_safe 的拦截逻辑——这是「零容忍误操作」的最后一道闸，
必须保证：句柄失效 / 坐标越界 / 反作弊游戏 三类都拒绝。
真实 win32 调用用 patch 挡掉，测试不依赖有没有窗口在跑。
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from personai.automation import window_control
from personai.automation.screen_capture import region_offset
from personai.automation.types import WindowHandle


def _window(**kwargs) -> WindowHandle:
    base = dict(
        hwnd=1234,
        title="Some Visual Novel",
        process="game.exe",
        x=100,
        y=50,
        width=1280,
        height=720,
    )
    base.update(kwargs)
    return WindowHandle(**base)


class VerifyClickSafeTest(unittest.TestCase):
    """三重检查：句柄有效 → 坐标在窗口内 → 非反作弊游戏。"""

    def setUp(self) -> None:
        if not window_control.available():
            self.skipTest("win32gui 不可用（非 Windows）")

    def test_accepts_normal_click(self) -> None:
        with patch.object(window_control.win32gui, "IsWindow", return_value=True), patch.object(
            window_control.win32gui, "IsWindowVisible", return_value=True
        ):
            ok, err = window_control.verify_click_safe(_window(), 640, 600)
        self.assertTrue(ok, err)
        self.assertEqual(err, "")

    def test_rejects_dead_handle(self) -> None:
        with patch.object(window_control.win32gui, "IsWindow", return_value=False):
            ok, err = window_control.verify_click_safe(_window(), 640, 600)
        self.assertFalse(ok)
        self.assertIn("失效", err)

    def test_rejects_invisible_window(self) -> None:
        with patch.object(window_control.win32gui, "IsWindow", return_value=True), patch.object(
            window_control.win32gui, "IsWindowVisible", return_value=False
        ):
            ok, err = window_control.verify_click_safe(_window(), 640, 600)
        self.assertFalse(ok)
        self.assertIn("不可见", err)

    def test_rejects_negative_coords(self) -> None:
        with patch.object(window_control.win32gui, "IsWindow", return_value=True), patch.object(
            window_control.win32gui, "IsWindowVisible", return_value=True
        ):
            ok, err = window_control.verify_click_safe(_window(), -5, 100)
        self.assertFalse(ok)
        self.assertIn("负数", err)

    def test_rejects_coords_outside_window(self) -> None:
        """越界坐标必须拒绝——否则点击会落到窗口外的桌面/任务栏。"""
        with patch.object(window_control.win32gui, "IsWindow", return_value=True), patch.object(
            window_control.win32gui, "IsWindowVisible", return_value=True
        ):
            ok, err = window_control.verify_click_safe(_window(), 1280, 300)
        self.assertFalse(ok)
        self.assertIn("超出窗口范围", err)

    def test_rejects_anti_cheat_game_by_process(self) -> None:
        """内核级反作弊游戏一律拒绝——有封号风险。"""
        window = _window(
            title="三角洲行动",
            process="DeltaForceClient-Win64-Shipping.exe",
        )
        with patch.object(window_control.win32gui, "IsWindow", return_value=True), patch.object(
            window_control.win32gui, "IsWindowVisible", return_value=True
        ):
            ok, err = window_control.verify_click_safe(window, 640, 600)
        self.assertFalse(ok)
        self.assertIn("反作弊", err)

    def test_rejects_anti_cheat_game_by_title(self) -> None:
        window = _window(title="VALORANT", process="unknown.exe")
        with patch.object(window_control.win32gui, "IsWindow", return_value=True), patch.object(
            window_control.win32gui, "IsWindowVisible", return_value=True
        ):
            ok, err = window_control.verify_click_safe(window, 640, 600)
        self.assertFalse(ok)
        self.assertIn("反作弊", err)


class WindowHandleGeometryTest(unittest.TestCase):
    def test_to_absolute_maps_ratio_to_screen(self) -> None:
        window = _window(x=100, y=50, width=1280, height=720)
        self.assertEqual(window.to_absolute(0.5, 0.85), (740, 662))

    def test_rect_tuple(self) -> None:
        self.assertEqual(_window().rect, (100, 50, 1280, 720))


class RegionOffsetTest(unittest.TestCase):
    """region 偏移用于把子区域内的 OCR bbox 还原成窗口坐标。"""

    def test_none_region_is_origin(self) -> None:
        self.assertEqual(region_offset(None), (0, 0))

    def test_reads_offset(self) -> None:
        self.assertEqual(region_offset({"x": 40, "y": 300}), (40, 300))

    def test_clamps_negative_offset(self) -> None:
        self.assertEqual(region_offset({"x": -10, "y": -20}), (0, 0))


if __name__ == "__main__":
    unittest.main()
