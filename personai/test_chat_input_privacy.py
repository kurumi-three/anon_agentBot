"""Text/voice separation and explicit background-capture controls (no devices)."""
import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QWidget, QMessageBox

from personai.desktop.chat_panel import ChatPanel
from personai.desktop.tray import TrayController


class ReplyInputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.config = patch("personai.desktop.chat_panel.load_app_config", return_value={})
        self.config.start()
        self.addCleanup(self.config.stop)
        self.panel = ChatPanel()
        self.addCleanup(self.panel.deleteLater)

    def test_typing_clears_previous_voice_followup(self):
        self.panel._last_input_via_voice = True
        self.panel._arm_followup()
        self.panel.input.setPlainText("hello")
        with patch.object(self.panel, "_send_text") as send:
            self.panel._send()
        send.assert_called_once_with("hello", render_user=True)
        self.assertFalse(self.panel._last_input_via_voice)
        self.assertFalse(self.panel._in_followup())

    def test_text_reply_does_not_offer_voice_followup(self):
        with patch.object(self.panel, "_set_status") as status:
            self.panel._on_done("")
        status.assert_called_with("已回复")
        self.assertFalse(self.panel._in_followup())

    def test_voice_reply_keeps_followup(self):
        self.panel._last_input_via_voice = True
        self.panel._on_done("")
        self.assertTrue(self.panel._in_followup())

    def test_text_tts_finish_does_not_open_followup(self):
        self.panel.on_tts_state(False)
        self.assertFalse(self.panel._in_followup())

    def test_text_tts_suspend_resume_does_not_open_followup(self):
        self.panel._speech_suspended = True
        self.panel.on_tts_state(False)
        self.assertFalse(self.panel._speech_suspended)
        self.assertFalse(self.panel._in_followup())

    def test_voice_tts_finish_keeps_followup(self):
        self.panel._last_input_via_voice = True
        for suspended in (False, True):
            self.panel._speech_suspended = suspended
            self.panel.on_tts_state(False)
            self.assertTrue(self.panel._in_followup())

    def test_mic_button_never_takes_keyboard_focus(self):
        # 焦点落到麦克风按钮上再敲空格/回车会开麦。导入资料时用户在敲科目名,
        # Tab 或点按钮边缘都可能把焦点带过去,所以按钮不接键盘焦点。
        from PySide6.QtCore import Qt

        self.assertEqual(self.panel.mic_btn.focusPolicy(), Qt.FocusPolicy.NoFocus)

    def test_text_confirm_does_not_open_mic(self):
        # 打字发的请求触发工具确认:等待回答期间不该开麦,用户会在输入框回答
        import threading

        self.panel._select_text_input()
        speech = Mock()
        speech.is_recording = False
        self.panel._speech_input = speech
        box: dict = {}
        with patch("personai.desktop.chat_panel.load_app_config", return_value={"speechInputEnabled": True}):
            self.panel._on_confirm_request({"name": "import_study_material"}, box, threading.Event())
            self.panel._tick_confirm()
        speech.start_recording.assert_not_called()
        self.assertTrue(self.panel.input.hasFocus() or not self.panel.isVisible())
        self.panel._clear_pending_confirm()

    def test_typed_request_blocks_mic_even_if_text_flag_lost(self):
        # 打字模式标记被别的路径清掉时,仍以「这句是打字发的」为准,不开麦
        import threading

        self.panel._text_input_active = False
        self.panel._last_input_via_voice = False
        speech = Mock()
        speech.is_recording = False
        self.panel._speech_input = speech
        with patch("personai.desktop.chat_panel.load_app_config", return_value={"speechInputEnabled": True}):
            self.panel._on_confirm_request({"name": "import_study_material"}, {}, threading.Event())
            self.panel._tick_confirm()
        speech.start_recording.assert_not_called()
        self.assertIn("输入框", self.panel.status_label.text())
        self.panel._clear_pending_confirm()

    def test_voice_request_still_listens_for_answer(self):
        import threading

        self.panel._text_input_active = False
        self.panel._last_input_via_voice = True
        speech = Mock()
        speech.is_recording = False
        self.panel._speech_input = speech
        with patch("personai.desktop.chat_panel.load_app_config", return_value={"speechInputEnabled": True}):
            self.panel._on_confirm_request({"name": "import_study_material"}, {}, threading.Event())
            self.panel._tick_confirm()
        speech.start_recording.assert_called_once()
        self.panel._clear_pending_confirm()

    def test_confirm_question_lands_before_pending_reply_bubble(self):
        # 时间线是「问 → 答 → 结果」,气泡顺序也必须是;占位气泡要挪到问题后面
        import threading

        from personai.desktop.chat_panel import _Bubble

        self.panel._cur_text = ""
        self.panel._cur_bubble = self.panel._add_bubble("▍", "assistant")
        self.panel._on_confirm_request({"name": "import_study_material"}, {}, threading.Event())
        bubbles = []
        for i in range(1, self.panel.msg_layout.count()):
            w = self.panel.msg_layout.itemAt(i).widget()
            b = w.findChild(_Bubble) if w is not None else None
            if b is not None:
                bubbles.append(b)
        self.assertIs(bubbles[-1], self.panel._cur_bubble)
        self.assertIn("可以吗", bubbles[-2].text())
        self.panel._clear_pending_confirm()


class CaptureControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.pet = QWidget()
        self.restart = Mock()
        self.tray = TrayController(self.pet, on_vision_changed=self.restart)
        self.addCleanup(self.pet.deleteLater)
        self.addCleanup(self.tray.tray.hide)
        for target, value in (
            ("personai.workspaces.get_active", None),
            ("personai.config.load_app_config", {}),
            ("personai.settings_store.load_vision_settings", {"enabled": True}),
        ):
            p = patch(target, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        p = patch("personai.settings_store.save_vision_settings")
        self.save = p.start()
        self.addCleanup(p.stop)

    def test_refresh_does_not_save_or_restart(self):
        self.tray._refresh_menu_status()
        self.assertTrue(self.tray._act_vision.isChecked())
        self.save.assert_not_called()
        self.restart.assert_not_called()

    def test_disable_persists_and_restarts_without_confirmation(self):
        with patch.object(self.tray, "_tray_confirm") as question:
            self.tray._toggle_vision(False)
        question.assert_not_called()
        self.save.assert_called_once_with({"enabled": False})
        self.restart.assert_called_once_with()

    def test_rejected_enable_does_not_change_settings(self):
        with patch.object(self.tray, "_tray_confirm", return_value=False):
            self.tray._toggle_vision(True)
        self.save.assert_not_called()
        self.restart.assert_not_called()

    def test_enable_requires_confirmation(self):
        with patch.object(self.tray, "_tray_confirm", return_value=True):
            self.tray._toggle_vision(True)
        self.save.assert_called_once_with({"enabled": True})
        self.restart.assert_called_once_with()

    def test_save_failure_does_not_restart(self):
        self.save.side_effect = OSError("denied")
        with patch.object(self.tray, "_tray_warning") as warning:
            self.tray._toggle_vision(False)
        warning.assert_called_once()
        self.restart.assert_not_called()


if __name__ == "__main__":
    unittest.main()
