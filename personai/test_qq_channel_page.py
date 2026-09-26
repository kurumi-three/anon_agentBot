import os
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from qfluentwidgets import FluentIcon

from personai.qq_channel import QQSettings
from personai.qq_channel_page import QQChannelPage


class QQChannelPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.service = Mock()
        self.service.status.return_value = {'state':'disabled','error':'','running':False}
        self.service.restart.return_value = True
        with patch('personai.qq_channel_page.load_qq_settings', return_value=QQSettings()):
            self.page = QQChannelPage(service=self.service)
        self.addCleanup(self.page.deleteLater)

    def wait_idle(self):
        deadline = time.monotonic() + 3
        while self.page._busy and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.005)
        self.app.processEvents()
        self.assertFalse(self.page._busy)

    def test_page_does_not_start_service_or_reveal_password(self):
        self.service.restart.assert_not_called()
        self.assertEqual(self.page.token.text(), '')
        self.assertEqual(self.page.token.echoMode(), self.page.token.EchoMode.Password)
        self.assertIsNotNone(FluentIcon.CHAT)

    def test_save_passes_explicit_settings_in_worker_and_clears_password(self):
        self.page.enabled.setChecked(True)
        self.page.bot.setText('1234567')
        self.page.owner.setText('7654321')
        self.page.token.setText('a-local-test-token')
        threads = []
        def save(settings, **kwargs):
            threads.append(threading.get_ident())
            self.assertEqual(settings.owner_id, '7654321')
            self.assertEqual(kwargs['new_token'], 'a-local-test-token')
        with patch('personai.qq_channel_page.save_qq_settings', side_effect=save):
            self.page.save_button.click()
            self.wait_idle()
        self.service.restart.assert_called_once()
        self.assertNotEqual(threads, [threading.get_ident()])
        self.assertEqual(self.page.token.text(), '')

    def test_save_error_does_not_restart_or_erase_input(self):
        self.page.token.setText('still-needed')
        with patch('personai.qq_channel_page.save_qq_settings', side_effect=ValueError('检查账号')):
            self.page.save_button.click()
            self.wait_idle()
        self.service.restart.assert_not_called()
        self.assertEqual(self.page.token.text(), 'still-needed')
        self.assertIn('检查账号', self.page.feedback.text())

    def test_settings_remain_responsive_during_restart(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        ticks = []
        timer = QTimer()
        timer.setInterval(5)
        timer.timeout.connect(lambda: ticks.append(True))
        timer.start()
        def restart():
            entered.set()
            release.wait(2)
            return True
        self.service.restart.side_effect = restart
        with patch('personai.qq_channel_page.save_qq_settings'):
            self.page.save_button.click()
            self.assertTrue(entered.wait(1))
            deadline = time.monotonic() + 0.08
            while time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.005)
            self.assertTrue(ticks)
            self.assertFalse(self.page.save_button.isEnabled())
            release.set()
            self.wait_idle()
        timer.stop()


if __name__ == '__main__':
    unittest.main()
