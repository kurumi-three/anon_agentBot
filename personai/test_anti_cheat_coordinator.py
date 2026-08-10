"""AntiCheatCoordinator 单测:隐私/封号防线的联动决策全路径。

原先这段逻辑是 app.run() 里的闭包,全项目风险最高的无测试路径。
全部用注入的假对象,不碰 Qt、不碰真实配置。
"""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from personai.anti_cheat_coordinator import AntiCheatCoordinator


class _FakePet:
    def __init__(self, force_visible: bool = False) -> None:
        self._force_visible = force_visible
        self.hidden = False
        self.shown = False

    def hide(self) -> None:
        self.hidden = True

    def show(self) -> None:
        self.shown = True


class _FakeVision:
    def __init__(self) -> None:
        self.paused: list[bool] = []

    def set_paused(self, value: bool) -> None:
        self.paused.append(value)


class _FakeWorkspaces:
    def __init__(self) -> None:
        self.hidden = False
        self.shown = False

    def hide_all(self) -> None:
        self.hidden = True

    def show_all(self) -> None:
        self.shown = True


_MATCH = SimpleNamespace(game="SomeGame", engine="EAC")


def _make(*, auto_hide: bool, force_visible: bool = False):
    pet = _FakePet(force_visible)
    vision = _FakeVision()
    ws = _FakeWorkspaces()
    coord = AntiCheatCoordinator(
        pet=pet,
        vision_watcher=vision,
        workspace_manager=ws,
        load_config=lambda: {"antiCheatAutoHidePet": auto_hide},
    )
    return coord, pet, vision, ws


class HitTests(unittest.TestCase):
    def test_hit_always_pauses_vision(self) -> None:
        coord, pet, vision, _ws = _make(auto_hide=False)
        coord.on_anti_cheat(True, _MATCH)
        self.assertEqual(vision.paused, [True])
        self.assertFalse(pet.hidden, "默认不隐藏桌宠(overlay 不触发封号)")
        self.assertFalse(coord.hidden_by_anti_cheat)

    def test_hit_with_auto_hide_hides_pet_and_workspaces(self) -> None:
        coord, pet, vision, ws = _make(auto_hide=True)
        coord.on_anti_cheat(True, _MATCH)
        self.assertEqual(vision.paused, [True])
        self.assertTrue(pet.hidden)
        self.assertTrue(ws.hidden)
        self.assertTrue(coord.hidden_by_anti_cheat)

    def test_force_visible_pet_is_not_hidden(self) -> None:
        # 用户刚点过「显示桌宠」:截图仍要暂停,但不许再把桌宠藏回去
        coord, pet, vision, _ws = _make(auto_hide=True, force_visible=True)
        coord.on_anti_cheat(True, _MATCH)
        self.assertEqual(vision.paused, [True])
        self.assertFalse(pet.hidden)
        self.assertFalse(coord.hidden_by_anti_cheat)


class ClearTests(unittest.TestCase):
    def test_clear_restores_only_what_anti_cheat_hid(self) -> None:
        coord, pet, vision, ws = _make(auto_hide=True)
        coord.on_anti_cheat(True, _MATCH)
        coord.on_anti_cheat(False, None)
        self.assertEqual(vision.paused, [True, False])
        self.assertTrue(pet.shown)
        self.assertTrue(ws.shown)
        self.assertFalse(pet._force_visible, "解除时应清掉强制可见标记")
        self.assertFalse(coord.hidden_by_anti_cheat)

    def test_clear_does_not_show_pet_user_hid_manually(self) -> None:
        # 桌宠是用户自己藏的(联动从未隐藏过) → 解除时不许擅自弹出来
        coord, pet, vision, _ws = _make(auto_hide=False)
        coord.on_anti_cheat(True, _MATCH)
        coord.on_anti_cheat(False, None)
        self.assertEqual(vision.paused, [True, False])
        self.assertFalse(pet.shown)

    def test_active_with_no_match_is_treated_as_clear(self) -> None:
        # 与原闭包行为一致:active 但 match=None 走解除分支
        coord, _pet, vision, _ws = _make(auto_hide=True)
        coord.on_anti_cheat(True, None)
        self.assertEqual(vision.paused, [False])

    def test_hit_clear_hit_cycle(self) -> None:
        coord, pet, vision, ws = _make(auto_hide=True)
        coord.on_anti_cheat(True, _MATCH)
        coord.on_anti_cheat(False, None)
        pet.hidden = False
        coord.on_anti_cheat(True, _MATCH)
        self.assertTrue(pet.hidden, "第二轮命中仍应隐藏")
        self.assertEqual(vision.paused, [True, False, True])


if __name__ == "__main__":
    unittest.main()
