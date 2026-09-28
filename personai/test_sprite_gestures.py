"""立绘手势划分：单击 = 摸头，双击 = 开关聊天。

两次真实事故推着走到这个设计：

1. 抚摸区吃掉点击 —— 早先「命中头部就吞掉点击」，靠"身体/裙子不在抚摸
   规则里"给单击开关聊天留入口。等立绘被裁成半身像(0.7)之后身体全没了，
   可见区域只剩前发/后发/脸/五官，于是每一次点击都被吞，聊天窗再也开不了
   也关不掉；那个关不掉的置顶透明窗还会吃光它盖住那片屏幕的点击。

2. 双击自我抵消 —— Qt 的双击序列是 按下→松开→双击→松开，QWidget 默认把
   「双击」当成又一次按下。靠单击开关聊天时，双击会开一次又关一次，
   看起来完全没反应。

手势分开之后，两类冲突都不可能再发生：抚摸区盖满整个立绘也挡不住聊天入口。
"""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from personai.desktop.live2d_pet import _TOUCH_RULES, Live2DPet  # noqa: E402


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    return app if isinstance(app, QApplication) else QApplication([])


class _FakeRenderer:
    def __init__(self, hits) -> None:
        self._hits = hits

    def hit_part(self, handle, x, y):
        return list(self._hits)


class _FakeEvent:
    def __init__(self, button=Qt.MouseButton.LeftButton) -> None:
        self._button = button
        self.accepted = False

    def button(self):
        return self._button

    def globalPosition(self):  # noqa: N802
        class _P:
            @staticmethod
            def toPoint():  # noqa: N802
                return QPoint(5, 5)

        return _P()

    def position(self):
        return QPointF(5.0, 5.0)

    def accept(self):
        self.accepted = True


class _Bare(Live2DPet):
    """只初始化 QWidget 基类,跳过 Live2DPet 里要 GL 和真模型的那一堆。

    基类必须真初始化——否则右键分支里的 super() 会被 shiboken 拒绝。
    """

    def __init__(self) -> None:  # noqa: D107
        QWidget.__init__(self)


def _pet(hits=("Part13",), part_names=None):
    pet = _Bare()
    pet._handle = object()
    pet._renderer = _FakeRenderer(hits)
    pet._part_names = part_names if part_names is not None else {"Part13": "前发"}
    pet._dragging = True
    pet._moved = False
    pet._press_pos = QPoint(5, 5)
    pet._no_button_ticks = 0
    pet._suppress_next_click = False
    pet.devicePixelRatioF = lambda: 1.0  # type: ignore[method-assign]
    pet.toggles = []
    pet.pets = []
    pet._on_click = lambda: pet.toggles.append(1)
    pet._on_drag_window = lambda pos, pressed: None
    pet.set_emotion = lambda emotion: pet.pets.append(emotion)  # type: ignore
    return pet


class GestureSplitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = _ensure_app()

    def test_single_click_pets_and_does_not_toggle(self) -> None:
        pet = _pet()
        Live2DPet.mouseReleaseEvent(pet, _FakeEvent())

        self.assertEqual(pet.pets, ["开心"], "单击 = 摸头")
        self.assertEqual(pet.toggles, [], "单击不该开关聊天")

    def test_double_click_toggles_chat(self) -> None:
        pet = _pet()
        Live2DPet.mouseDoubleClickEvent(pet, _FakeEvent())

        self.assertEqual(pet.toggles, [1], "双击 = 开关聊天")

    def test_double_click_toggles_exactly_once(self) -> None:
        """Qt 双击序列：按下→松开→双击→松开。整串下来只能切换一次。

        原实现靠单击切换，这一串会切两次(开一次又关一次),看着毫无反应。
        """
        pet = _pet()
        # 第一次松开（单击那一半）
        Live2DPet.mouseReleaseEvent(pet, _FakeEvent())
        # 双击事件
        pet._dragging = True
        Live2DPet.mouseDoubleClickEvent(pet, _FakeEvent())
        # 双击后紧跟的第二次松开
        pet._dragging = True
        Live2DPet.mouseReleaseEvent(pet, _FakeEvent())

        self.assertEqual(pet.toggles, [1], "整个双击序列只许切换一次")
        self.assertEqual(pet.pets, ["开心"], "尾随的那次松开不该再摸一次头")

    def test_bust_crop_parts_still_reach_the_toggle(self) -> None:
        """半身裁剪后可见的就这几个部件——它们都不该挡住双击开关聊天。

        这正是事故现场：原实现下点这些部件永远打不开聊天。
        """
        for pid, name in (
            ("Part13", "前发"),
            ("Part47", "后发"),
            ("Part22", "脸"),
            ("Part15", "五官"),
        ):
            with self.subTest(part=name):
                pet = _pet(hits=(pid,), part_names={pid: name})
                Live2DPet.mouseDoubleClickEvent(pet, _FakeEvent())
                self.assertEqual(pet.toggles, [1], f"点{name}双击也必须能开关聊天")

    def test_right_double_click_is_ignored(self) -> None:
        # 右键要交回基类处理,所以得用真的 QMouseEvent(假事件过不了 super)
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QMouseEvent

        pet = _pet()
        real = QMouseEvent(
            QEvent.Type.MouseButtonDblClick,
            QPointF(5.0, 5.0),
            QPointF(5.0, 5.0),
            Qt.MouseButton.RightButton,
            Qt.MouseButton.RightButton,
            Qt.KeyboardModifier.NoModifier,
        )
        Live2DPet.mouseDoubleClickEvent(pet, real)
        self.assertEqual(pet.toggles, [], "右键双击不该开关聊天(右键是菜单)")

    def test_drag_is_not_a_click(self) -> None:
        pet = _pet()
        pet._moved = True  # 拖动过
        Live2DPet.mouseReleaseEvent(pet, _FakeEvent())
        self.assertEqual(pet.pets, [], "拖动窗口不该被当成摸头")
        self.assertEqual(pet.toggles, [])

    def test_touch_rules_still_cover_the_head(self) -> None:
        names = [kw for keywords, _e in _TOUCH_RULES for kw in keywords]
        self.assertIn("发", names)
        self.assertIn("脸", names)


class DoroSpriteGestureTests(unittest.TestCase):
    """Doro 兜底立绘要用同一套手势,否则换回它又变成单击切换。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls._app = _ensure_app()

    def _doro(self):
        from personai.desktop.pet_sprite import PetSprite

        sprite = PetSprite.__new__(PetSprite)
        QWidget.__init__(sprite)
        sprite._dragging = True
        sprite._moved = False
        sprite._press_pos = QPoint(5, 5)
        sprite._suppress_next_click = False
        sprite.toggles = []
        sprite._on_click = lambda: sprite.toggles.append(1)
        sprite._on_drag_window = lambda pos, pressed: None
        return sprite

    def test_single_click_does_not_toggle(self) -> None:
        from personai.desktop.pet_sprite import PetSprite

        sprite = self._doro()
        PetSprite.mouseReleaseEvent(sprite, _FakeEvent())
        self.assertEqual(sprite.toggles, [])

    def test_double_click_toggles(self) -> None:
        from personai.desktop.pet_sprite import PetSprite

        sprite = self._doro()
        PetSprite.mouseDoubleClickEvent(sprite, _FakeEvent())
        self.assertEqual(sprite.toggles, [1])


if __name__ == "__main__":
    unittest.main()
