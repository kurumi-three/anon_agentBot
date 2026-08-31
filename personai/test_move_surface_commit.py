"""移动窗口之后必须强制分层窗口重新提交。

真实事故：用户「挪动一下桌宠，它就不动了；不动就会动」。
截屏实测(移动前后各 16 张)：

    移动前   app画了66帧 | 屏幕 16/16 张不同   ← 正常
    移动后   app画了75帧 | 屏幕  1/16 张不同   ← 画了但提交不到屏幕
    再移动   app画了76帧 | 屏幕  1/16 张不同   ← 且不会自己恢复

桌宠是 Frameless + Tool + WA_TranslucentBackground，在 Windows 上走分层
窗口。移动之后 Qt 的局部刷新就不再落到屏幕上，而当时**没有任何地方**在
移动后触发重新提交——_refresh_composited_surface 只在尺寸/裁剪变化时调。

用户的手动绕法「切回全身再切回来就好了」之所以有效，正是因为那条路会改尺寸。

三种手段实测下来只有最后一种有效：
    子控件 update()   → 移动后完全无效，仍 1/16
    整窗 repaint()    → 仍然无效，仍 1/16
    尺寸变化 1 像素   → 有效，恢复 16/16
"""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSize  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from personai import window_pet as wp  # noqa: E402


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    return app if isinstance(app, QApplication) else QApplication([])


class MoveForcesSurfaceCommitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = _ensure_app()

    def setUp(self) -> None:
        self.pet = wp.PetWindow()
        self.pet.show()
        for _ in range(4):
            self._app.processEvents()

    def tearDown(self) -> None:
        self.pet.close()
        self.pet.deleteLater()

    def test_move_schedules_a_surface_commit(self) -> None:
        timer = self.pet._surface_refresh_timer
        timer.stop()

        self.pet.move(self.pet.x() + 40, self.pet.y() + 40)
        for _ in range(2):
            self._app.processEvents()

        self.assertTrue(
            timer.isActive(), "移动之后必须安排一次整窗重新提交,否则画面从此定格"
        )

    def test_drag_burst_is_coalesced(self) -> None:
        """拖动会连发大量 move 事件,拖动**过程中**一次都不许提交。

        提交手段是改 1 像素尺寸;拖动时每秒抖十几次,肉眼看得出来在抽搐。
        定时器必须是「可重启的单次」——每来一个 move 就往后推,拖停才触发。
        """
        timer = self.pet._surface_refresh_timer
        timer.stop()
        commits = []
        self.pet._force_surface_commit = lambda: commits.append(1)  # type: ignore

        for _ in range(20):
            self.pet.move(self.pet.x() + 1, self.pet.y())
            self._app.processEvents()

        self.assertTrue(timer.isSingleShot(), "必须是单次定时器")
        self.assertTrue(timer.isActive(), "拖停后还要触发一次")
        self.assertEqual(commits, [], "拖动过程中一次都不许提交,否则会抖")

    def test_move_restarts_the_timer_rather_than_letting_it_fire(self) -> None:
        """连续移动要把提交一路往后推,而不是中途放行。"""
        timer = self.pet._surface_refresh_timer
        timer.stop()
        self.pet.move(self.pet.x() + 5, self.pet.y())
        self._app.processEvents()
        first = timer.remainingTime()

        self.pet.move(self.pet.x() + 5, self.pet.y())
        self._app.processEvents()
        second = timer.remainingTime()

        self.assertGreaterEqual(
            second, first - 20, "后一次移动应当把倒计时重置回去,而不是继续走"
        )

    def test_commit_nudges_both_sprite_and_window(self) -> None:
        """必须同时动**立绘自己**的尺寸。

        用户机器上的日志显示:只改窗口尺寸时,修复连续失败 9 次、画面始终
        不恢复,而且故障只在半身态出现——那时立绘只是窗口中间的一小块,
        改窗口高度不会让立绘那块的合成表面重建。用户的手动绕法「切回全身
        再切回来」之所以每次都灵,正因为它改的是立绘尺寸。
        """
        win_before = self.pet.size()
        sprite_before = self.pet.sprite.size()

        self.pet._force_surface_commit()

        self.assertNotEqual(self.pet.size(), win_before, "窗口尺寸要动")
        self.assertNotEqual(
            self.pet.sprite.size(), sprite_before, "立绘尺寸也必须动,否则修不好"
        )

        for _ in range(4):
            self._app.processEvents()
        self.assertEqual(self.pet.size(), win_before, "改完必须还原,不能留下 1 像素")
        self.assertEqual(self.pet.sprite.size(), sprite_before)

    def test_restore_recomputes_instead_of_replaying_old_size(self) -> None:
        """恢复要用 _apply_heights 重算,不能写回记住的旧值。

        中途若发生开合/裁剪变化,把旧值写回去会直接破坏布局。
        """
        import inspect

        src = inspect.getsource(wp.PetWindow._restore_after_nudge)
        self.assertIn("_apply_heights", src)

    def test_commit_is_skipped_when_hidden(self) -> None:
        # 反作弊隐藏桌宠期间不该做无谓的几何抖动
        self.pet.hide()
        for _ in range(2):
            self._app.processEvents()
        before = self.pet.size()
        self.pet._force_surface_commit()
        self.assertEqual(self.pet.size(), before)


if __name__ == "__main__":
    unittest.main()
