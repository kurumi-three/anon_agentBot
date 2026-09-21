"""能力开关页单测：嵌套读写、离屏实例化、开关保存链路。

Qt 页面按项目惯例离屏实例化验证（py_compile 查不出信号连接/控件语义错误）；
保存链路 patch 掉 load/save 与 registry 失效，不碰真实配置。
"""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from personai import capabilities_page as cp  # noqa: E402


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    return app if isinstance(app, QApplication) else QApplication([])


class NestedAccessTest(unittest.TestCase):
    def test_get_nested(self) -> None:
        cfg = {"tools": {"webAccess": {"enabled": True}}}
        self.assertTrue(cp._get_nested(cfg, "tools.webAccess.enabled"))
        self.assertIsNone(cp._get_nested(cfg, "tools.nope.enabled"))
        self.assertIsNone(cp._get_nested({}, "petChat.enabled"))

    def test_set_nested_creates_path(self) -> None:
        cfg: dict = {}
        cp._set_nested(cfg, "tools.learnSkill.enabled", True)
        self.assertTrue(cfg["tools"]["learnSkill"]["enabled"])

    def test_set_nested_preserves_siblings(self) -> None:
        cfg = {"tools": {"webAccess": {"enabled": True, "maxResults": 5}}}
        cp._set_nested(cfg, "tools.webAccess.enabled", False)
        self.assertEqual(cfg["tools"]["webAccess"]["maxResults"], 5)
        self.assertFalse(cfg["tools"]["webAccess"]["enabled"])

    def test_set_nested_none_removes(self) -> None:
        cfg = {"visionProviderId": "p1"}
        cp._set_nested(cfg, "visionProviderId", None)
        self.assertNotIn("visionProviderId", cfg)


class PageSmokeTest(unittest.TestCase):
    """离屏建页：控件全部建出来、按配置回填、开关保存走对路径。"""

    def _make_page(self, cfg: dict) -> "cp.CapabilitiesPage":
        _ensure_app()
        with patch.object(cp, "load_app_config", return_value=dict(cfg)):
            return cp.CapabilitiesPage()

    def test_builds_and_reflects_config(self) -> None:
        page = self._make_page(
            {
                "tools": {"webAccess": {"enabled": True}},
                "petChat": {"enabled": False},
                "speechFollowupSeconds": 60,
            }
        )
        self.assertTrue(page._rows["tools.webAccess.enabled"].switch.isChecked())
        self.assertNotIn("petChat.enabled", page._rows)
        # 未配置的项落默认值
        self.assertFalse(page._rows["tools.learnSkill.enabled"].switch.isChecked())
        self.assertFalse(page._rows["autoReview.readArtifacts"].switch.isChecked())
        self.assertTrue(page._rows["deskNotes.enabled"].switch.isChecked())
        self.assertEqual(page.followup_spin.value(), 60)

    def test_toggle_saves_and_invalidates_registry(self) -> None:
        page = self._make_page({})
        saved: list[dict] = []
        invalidated: list[bool] = []
        with patch.object(cp, "load_app_config", return_value={}), patch.object(
            cp, "save_app_config", side_effect=saved.append
        ), patch(
            "personai.tools.registry.invalidate_default_registry",
            side_effect=lambda: invalidated.append(True),
        ):
            page._save_toggle("tools.webAccess.enabled", True)
        self.assertTrue(saved[0]["tools"]["webAccess"]["enabled"])
        self.assertEqual(invalidated, [True])

    def test_non_tools_toggle_skips_registry(self) -> None:
        page = self._make_page({})
        saved: list[dict] = []
        invalidated: list[bool] = []
        with patch.object(cp, "load_app_config", return_value={}), patch.object(
            cp, "save_app_config", side_effect=saved.append
        ), patch(
            "personai.tools.registry.invalidate_default_registry",
            side_effect=lambda: invalidated.append(True),
        ):
            page._save_toggle("petChat.enabled", False)
        self.assertFalse(saved[0]["petChat"]["enabled"])
        self.assertEqual(invalidated, [])

    def test_vision_save_removes_when_following(self) -> None:
        page = self._make_page({"visionProviderId": "p_x"})
        saved: list[dict] = []
        with patch.object(
            cp, "load_app_config", return_value={"visionProviderId": "p_x"}
        ), patch.object(cp, "save_app_config", side_effect=saved.append):
            page.vision_combo.blockSignals(True)
            page.vision_combo.setCurrentIndex(0)  # 「跟随屏幕感知」
            page.vision_combo.blockSignals(False)
            page._save_vision(0)
        self.assertNotIn("visionProviderId", saved[0])


class ServiceRuntimeToggleTest(unittest.TestCase):
    """服务侧运行时开关：tick 里重查 enabled，关掉立即停摆。"""

    def test_desk_tick_respects_disabled(self) -> None:
        from personai.services import desk_watcher_service as dsvc

        scanned: list = []
        with patch.object(
            dsvc, "_load_desk_config", return_value=(False, 20)
        ), patch.object(
            dsvc.desk_notes, "scan_new_notes", side_effect=lambda *a, **k: scanned.append(1) or []
        ):
            service = dsvc.DeskWatcherService(None)
            service._tick()
        self.assertEqual(scanned, [])

    def test_pet_chat_tick_respects_disabled(self) -> None:
        from personai.services import pet_chat_service as psvc

        with patch.object(
            psvc,
            "_load_pet_chat_config",
            return_value={"enabled": False, "interval_minutes": 45, "daily_cap": 8},
        ), patch.object(psvc, "load_chat_state", side_effect=AssertionError("不该往下走")):
            service = psvc.PetChatService(None)
            service._tick()  # 不抛 = 在 enabled 检查处提前返回


if __name__ == "__main__":
    unittest.main()
