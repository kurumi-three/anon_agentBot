"""Settings navigation preserves drafts, external config changes and idle state."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QObject
from PySide6.QtWidgets import QApplication, QPushButton, QWidget
from qfluentwidgets import isDarkTheme

from personai import theme_presets
from personai.config import load_app_config
from personai.settings_center import SETTINGS_PAGES, SettingsCenter
from personai.task_canvas_window import _TaskCanvasBridge


class SettingsWorkspaceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"PERSONAI_DATA_DIR": self.temp.name})
        self.env.start()
        self.center = SettingsCenter()

    def tearDown(self):
        self.center.close()
        self.center.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.env.stop()
        self.temp.cleanup()

    def test_pages_are_lazy_and_keep_edits_across_navigation(self):
        self.assertEqual(self.center._pages, {})
        self.center.open_page("models")
        models = self.center._pages["models"]
        models.speech_wake_words_input.setText("测试唤醒词")
        self.center.open_page("appearance")
        self.center.open_page("models")
        self.assertIs(self.center._pages["models"], models)
        self.assertEqual(models.speech_wake_words_input.text(), "测试唤醒词")
        self.assertEqual(set(self.center._pages), {"models", "appearance"})

    def test_embedded_settings_only_show_categories_and_a_back_button(self):
        parent = QWidget()
        embedded = SettingsCenter(parent)
        try:
            self.assertEqual(set(embedded._nav_buttons), set(SETTINGS_PAGES))
            labels = [button.text().strip() for button in embedded.findChildren(QPushButton)]
            for title in ("空间概览", "工作会话", "委托箱", "档案柜"):
                self.assertNotIn(title, labels)
            self.assertEqual(labels.count("返回桌宠空间"), 1)
            seen = []
            embedded.workspace_requested.connect(seen.append)
            embedded.back_button.click()
            self.assertEqual(seen, [""])  # preserve the current Web page, not reset to overview
            self.assertEqual(embedded._pages, {})
        finally:
            parent.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_standalone_settings_do_not_offer_a_dead_return_link(self):
        self.assertIsNone(self.center.back_button)

    def test_saving_models_keeps_theme_changed_on_another_page(self):
        self.center.open_page("models")
        models = self.center._pages["models"]
        self.center.open_page("appearance")
        appearance = self.center._pages["appearance"]
        appearance._on_pick_preset("lilac")
        appearance._on_pick_mode("Dark")
        self.center.open_page("models")
        models.speech_wake_words_input.setText("小测试")
        with patch("personai.settings_dialog.InfoBar.success"):
            models._save()
        self.assertEqual(load_app_config()["speechWakeWords"], ["小测试"])
        self.assertEqual(theme_presets.load_ui_theme(), {"presetId": "lilac", "mode": "Dark"})
        self.assertTrue(isDarkTheme())

    def test_hidden_diagnostics_stop_polling(self):
        self.center.open_page("diagnostics")
        page = self.center._pages["diagnostics"]
        self.assertFalse(page._refresh_timer.isActive())
        self.center.show()
        self.app.processEvents()
        self.assertTrue(page._refresh_timer.isActive())
        self.center.open_page("appearance")
        self.assertFalse(page._refresh_timer.isActive())
        self.center.open_page("diagnostics")
        self.assertTrue(page._refresh_timer.isActive())
        self.center.hide()
        self.assertFalse(page._refresh_timer.isActive())

    def test_preview_and_vision_signals_are_forwarded(self):
        self.center.open_page("models")
        models = self.center._pages["models"]
        seen = []
        self.center.tts_preview_requested.connect(lambda *args: seen.append(args))
        models.tts_preview_requested.emit("request", "文本", {"ttsEngine": "edge"})
        self.assertEqual(seen, [("request", "文本", {"ttsEngine": "edge"})])
        with patch.object(models, "handle_tts_preview_state") as handle:
            self.center.set_tts_preview_state("request", "finished", "完成")
            handle.assert_called_once_with("request", "finished", "完成")
        changed = []
        self.center.vision_settings_changed.connect(lambda: changed.append(True))
        models.vision_settings_changed.emit()
        self.assertEqual(changed, [True])

    def test_settings_bridge_rejects_arbitrary_page_names(self):
        window = QObject()
        window.show_settings = Mock()
        bridge = _TaskCanvasBridge(None, window)
        try:
            self.assertFalse(json.loads(bridge.openSettings("../../secrets"))["ok"])
            window.show_settings.assert_not_called()
            self.assertTrue(json.loads(bridge.openSettings("qq"))["ok"])
            window.show_settings.assert_called_once_with("qq")
        finally:
            bridge._cleanup()


if __name__ == "__main__":
    unittest.main()
