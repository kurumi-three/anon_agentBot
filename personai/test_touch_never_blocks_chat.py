"""点击立绘必须永远能开关聊天。

真实事故：立绘被裁成半身像(companionChatBottomCrop=0.7)后，身体和裙子
全被裁掉，可见区域只剩 前发/后发/脸/五官。而抚摸规则命中头部就吃掉点击，
于是**每一次点击都被拦截**，聊天窗再��开不了也关不掉。

用户看到的是「点两下立绘就卡死」，而且那个关不掉的置顶透明聊天窗
还会吃掉它盖住那片屏幕的所有点击 ——「那一片区域的软件都有问题」。

进程其实一直活着（日志里 49 秒后的点击照常处理），卡的是交互入口。
"""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from personai.live2d_pet import _TOUCH_RULES, Live2DPet  # noqa: E402


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    return app if isinstance(app, QApplication) else QApplication([])


class _FakeRenderer:
    def __init__(self, hits) -> None:
        self._hits = hits
        self.emotions: list = []

    def hit_part(self, handle, x, y):
        return list(self._hits)

    def set_emotion_expression(self, handle, expr):
        self.emotions.append(expr)

    def start_random_motion(self, handle, group=None):
        pass


class _Bare(Live2DPet):
    def __init__(self) -> None:  # noqa: D107
        pass


def _pet(hits, part_names):
    pet = _Bare()
    pet._handle = object()
    pet._renderer = _FakeRenderer(hits)
    pet._part_names = part_names
    pet.devicePixelRatioF = lambda: 1.0  # type: ignore[method-assign]
    pet.set_emotion = lambda emotion: pet._renderer.emotions.append(emotion)  # type: ignore
    return pet


class TouchNeverSwallowsClickTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = _ensure_app()

    def test_head_touch_plays_reaction_but_click_still_passes(self) -> None:
        pet = _pet(["Part13"], {"Part13": "前发"})

        swallowed = pet._touch_react(10.0, 10.0)

        self.assertFalse(swallowed, "抚摸反应绝不能吃掉点击——那是开关聊天的唯一入口")
        self.assertEqual(pet._renderer.emotions, ["开心"], "反应照播")

    def test_every_visible_part_of_a_bust_still_passes_the_click(self) -> None:
        """半身裁剪后可见的就这几个部件,它们必须都不拦截。

        这正是事故现场:悠小喵裁到 0.7 后只剩这些,原实现下每一次点击都被吃掉。
        """
        for pid, name in (
            ("Part13", "前发"),
            ("Part47", "后发"),
            ("Part22", "脸"),
            ("Part15", "五官"),
        ):
            with self.subTest(part=name):
                pet = _pet([pid], {pid: name})
                self.assertFalse(
                    pet._touch_react(10.0, 10.0),
                    f"点到{name}也必须能开关聊天",
                )

    def test_miss_passes_through_too(self) -> None:
        pet = _pet([], {})
        self.assertFalse(pet._touch_react(1.0, 1.0))
        self.assertEqual(pet._renderer.emotions, [], "没命中就不该有反应")

    def test_unmatched_part_passes_through(self) -> None:
        pet = _pet(["Part99"], {"Part99": "裙子"})
        self.assertFalse(pet._touch_react(1.0, 1.0))
        self.assertEqual(pet._renderer.emotions, [])

    def test_no_handle_is_safe(self) -> None:
        pet = _Bare()
        pet._handle = None
        self.assertFalse(pet._touch_react(1.0, 1.0))

    def test_touch_rules_still_cover_the_head(self) -> None:
        # 反应本身别被误删:规则表还在,还能认出头/发/脸
        names = [kw for keywords, _e in _TOUCH_RULES for kw in keywords]
        self.assertIn("发", names)
        self.assertIn("脸", names)


if __name__ == "__main__":
    unittest.main()
