from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402
from personai.plugins.manager import PluginManager  # noqa: E402
from personai.plugins_page import PluginsPage  # noqa: E402

EXAMPLE = Path(__file__).resolve().parent.parent / "examples/plugins/text-utils"


class PluginsPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.manager = PluginManager(Path(temp.name) / "plugins")
        self.addCleanup(self.manager.shutdown)
        self.page = PluginsPage(manager=self.manager)
        self.addCleanup(self.page.deleteLater)

    def wait_idle(self):
        deadline = time.monotonic() + 5
        while self.page._running and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        self.app.processEvents()
        self.assertEqual(self.page._running, 0, self.page.status.text())

    def test_buttons_install_enable_disable_uninstall_real_example(self):
        self.page.example_button.click()
        self.wait_idle()
        self.assertEqual(self.page.plugin_list.count(), 1)
        self.assertTrue(self.page.enable_button.isEnabled())
        self.assertFalse(self.manager.list_plugins()[0]["enabled"])
        with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Yes):
            self.page.enable_button.click()
            self.wait_idle()
        self.assertTrue(self.manager.list_plugins()[0]["enabled"], self.page.status.text())
        self.assertIn("text_stats", self.page.details.text())
        self.assertFalse(self.page.enable_button.isEnabled())
        self.page.disable_button.click()
        self.wait_idle()
        self.assertFalse(self.manager.list_plugins()[0]["enabled"])
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.page.uninstall_button.click()
            self.wait_idle()
        self.assertEqual(self.page.plugin_list.count(), 0)
        self.assertTrue((self.manager.root / "data/text-utils").is_dir())

    def test_declining_trust_does_not_launch_plugin(self):
        self.manager.install(EXAMPLE)
        self.page.refresh()
        with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.No):
            with patch.object(self.manager, "enable") as enable:
                self.page.enable_button.click()
                enable.assert_not_called()
        self.assertFalse(self.manager.list_plugins()[0]["enabled"])

    def test_install_work_does_not_block_gui_event_loop(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        ticks = []
        timer = QTimer()
        timer.setInterval(10)
        timer.timeout.connect(lambda: ticks.append(True))
        timer.start()
        def slow_install(_):
            entered.set()
            release.wait(2)
            return {}
        with patch.object(self.manager, "install", side_effect=slow_install):
            self.page.example_button.click()
            self.assertTrue(entered.wait(1))
            until = time.monotonic() + 0.1
            while time.monotonic() < until:
                self.app.processEvents()
                time.sleep(0.005)
            self.assertTrue(ticks)
            self.assertFalse(self.page.example_button.isEnabled())
            release.set()
            self.wait_idle()
        timer.stop()

    def test_install_failure_is_visible_and_controls_recover(self):
        from personai.plugins.package import PluginError
        with patch.object(self.manager, "install", side_effect=PluginError("清单无效")):
            self.page.example_button.click()
            self.wait_idle()
        self.assertIn("清单无效", self.page.status.text())
        self.assertTrue(self.page.example_button.isEnabled())


if __name__ == "__main__":
    unittest.main()
