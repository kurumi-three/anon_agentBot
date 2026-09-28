"""聊天开合切换立绘半身/全身的逻辑。

不拉 Live2D(要 GL 上下文和模型文件),用一个接口对齐的假立绘验证接线:
window_pet 必须在聊天打开时下发聊天裁剪、收起时下发全身裁剪。
"""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from personai.desktop import pet_window as wp  # noqa: E402


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    return app if isinstance(app, QApplication) else QApplication([])


class _FakeSprite:
    """接口对齐 Live2DPet 的最小替身。"""

    def __init__(self) -> None:
        self.crops: list[float] = []
        self.sizes: list[int] = []

    def set_bottom_crop(self, crop: float) -> None:
        self.crops.append(crop)

    def setFixedDisplaySize(self, size: int) -> None:  # noqa: N802
        self.sizes.append(size)

    def height(self) -> int:
        return 200

    def width(self) -> int:
        return 240


class _NoCropSprite(_FakeSprite):
    """Doro 立绘:没有 set_bottom_crop。"""

    set_bottom_crop = None


class _StableCanvasSprite(_FakeSprite):
    def __init__(self) -> None:
        super().__init__()
        self.clipped_states: list[tuple[int, float]] = []

    def set_clipped_display_state(
        self,
        render_size: int,
        crop: float,
    ) -> tuple[int, int]:
        self.clipped_states.append((render_size, crop))
        return render_size, round(500 * (1.0 - crop))


class SpriteCropSwitchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = _ensure_app()

    def _window(self, sprite):
        window = wp.PetWindow.__new__(wp.PetWindow)  # 不跑 __init__,只测这段逻辑
        window.sprite = sprite
        window._chat_visible = False
        return window

    def test_chat_open_uses_chat_crop(self) -> None:
        sprite = _FakeSprite()
        window = self._window(sprite)
        window._chat_visible = True
        with patch.object(
            wp,
            "load_app_config",
            return_value={"companionBottomCrop": 0.09, "companionChatBottomCrop": 0.45},
        ):
            window._update_sprite_size()
        self.assertEqual(sprite.crops, [0.45])
        self.assertEqual(sprite.sizes, [wp.SPRITE_SIZE_EXPANDED])

    def test_chat_closed_returns_to_full_body(self) -> None:
        sprite = _FakeSprite()
        window = self._window(sprite)
        with patch.object(
            wp,
            "load_app_config",
            return_value={"companionBottomCrop": 0.09, "companionChatBottomCrop": 0.45},
        ):
            window._update_sprite_size()
        self.assertEqual(sprite.crops, [0.09])
        self.assertEqual(sprite.sizes, [wp.SPRITE_SIZE_COMPACT])

    def test_missing_chat_crop_keeps_current_behaviour(self) -> None:
        # 没配聊天裁剪 → 沿用全身值,行为与改动前完全一致
        sprite = _FakeSprite()
        window = self._window(sprite)
        window._chat_visible = True
        with patch.object(
            wp, "load_app_config", return_value={"companionBottomCrop": 0.09}
        ):
            window._update_sprite_size()
        self.assertEqual(sprite.crops, [0.09])

    def test_sprite_without_crop_support_is_skipped(self) -> None:
        sprite = _NoCropSprite()
        window = self._window(sprite)
        window._chat_visible = True
        with patch.object(
            wp, "load_app_config", return_value={"companionChatBottomCrop": 0.45}
        ):
            window._update_sprite_size()  # 不许抛
        self.assertEqual(sprite.sizes, [wp.SPRITE_SIZE_EXPANDED])

    def test_bad_config_values_fall_back(self) -> None:
        sprite = _FakeSprite()
        window = self._window(sprite)
        window._chat_visible = True
        with patch.object(
            wp,
            "load_app_config",
            return_value={"companionBottomCrop": "呵呵", "companionChatBottomCrop": None},
        ):
            window._update_sprite_size()
        self.assertEqual(sprite.crops, [0.0])

    def test_crop_failure_does_not_break_toggle(self) -> None:
        class _Boom(_FakeSprite):
            def set_bottom_crop(self, crop: float) -> None:
                raise RuntimeError("boom")

        sprite = _Boom()
        window = self._window(sprite)
        window._chat_visible = True
        with patch.object(
            wp, "load_app_config", return_value={"companionChatBottomCrop": 0.45}
        ):
            window._update_sprite_size()
        self.assertEqual(sprite.sizes, [wp.SPRITE_SIZE_EXPANDED], "裁剪失败仍要正常改尺寸")

    def test_live2d_uses_one_canvas_and_changes_only_viewport(self) -> None:
        sprite = _StableCanvasSprite()
        window = self._window(sprite)
        with patch.object(
            wp,
            "load_app_config",
            return_value={"companionBottomCrop": 0.1, "companionChatBottomCrop": 0.7},
        ):
            window._update_sprite_size()
            window._chat_visible = True
            window._update_sprite_size()

        stable_size = max(wp.SPRITE_SIZE_COMPACT, wp.SPRITE_SIZE_EXPANDED)
        self.assertEqual(
            sprite.clipped_states,
            [(stable_size, 0.1), (stable_size, 0.7)],
        )
        self.assertEqual(sprite.sizes, [], "聊天开合不能再改变 Live2D 控件尺寸")
        self.assertEqual(sprite.crops, [], "裁剪应由父视口完成,不能再改变渲染画布")


class Live2DCropMathTests(unittest.TestCase):
    """set_bottom_crop 必须基于**未裁剪**的原始比例重算,不能在已裁过的值上再乘。"""

    def test_crop_is_recomputed_from_base_aspect(self) -> None:
        from personai.desktop.live2d_pet import Live2DPet

        pet = Live2DPet.__new__(Live2DPet)
        pet._base_aspect = 2.0
        pet._bottom_crop = 0.09
        pet._aspect = 2.0 * (1 - 0.09)
        pet._size = 240
        applied: list[int] = []
        pet.setFixedDisplaySize = applied.append  # type: ignore[method-assign]
        pet.update = lambda: None  # type: ignore[method-assign]

        Live2DPet.set_bottom_crop(pet, 0.45)
        self.assertAlmostEqual(pet._aspect, 2.0 * 0.55)

        # 切回去要能精确还原,不能越切越扁
        Live2DPet.set_bottom_crop(pet, 0.09)
        self.assertAlmostEqual(pet._aspect, 2.0 * 0.91)
        self.assertEqual(applied, [240, 240])

    def test_same_crop_is_a_noop(self) -> None:
        from personai.desktop.live2d_pet import Live2DPet

        pet = Live2DPet.__new__(Live2DPet)
        pet._base_aspect = 2.0
        pet._bottom_crop = 0.45
        pet._aspect = 1.1
        pet._size = 240
        pet.setFixedDisplaySize = lambda _s: self.fail("同值不该重设尺寸")  # type: ignore
        Live2DPet.set_bottom_crop(pet, 0.45)

    def test_display_state_applies_crop_and_size_once(self) -> None:
        from personai.desktop.live2d_pet import Live2DPet

        pet = Live2DPet.__new__(Live2DPet)
        pet._base_aspect = 2.0
        pet._bottom_crop = 0.09
        pet._aspect = 2.0 * (1 - 0.09)
        pet._size = 240
        pet.width = lambda: 240  # type: ignore[method-assign]
        pet.height = lambda: 437  # type: ignore[method-assign]
        applied: list[tuple[int, int]] = []
        pet.setFixedSize = lambda width, height: applied.append((width, height))  # type: ignore[method-assign]
        pet.update = lambda: None  # type: ignore[method-assign]
        pet._ensure_animation_timer = lambda: None  # type: ignore[method-assign]

        Live2DPet.set_display_state(pet, 260, 0.7)

        self.assertEqual(applied, [(260, round(260 * 2.0 * 0.3))])
        self.assertEqual(pet._size, 260)
        self.assertAlmostEqual(pet._aspect, 0.6)

    def test_clipped_display_state_keeps_canvas_geometry_stable(self) -> None:
        from personai.desktop.live2d_pet import Live2DPet

        pet = Live2DPet.__new__(Live2DPet)
        pet._base_aspect = 2.0
        pet._bottom_crop = 0.1
        pet._aspect = 1.8
        pet._size = 240
        geometry = [240, 432]
        applied: list[tuple[int, int]] = []
        pet.width = lambda: geometry[0]  # type: ignore[method-assign]
        pet.height = lambda: geometry[1]  # type: ignore[method-assign]

        def _resize(width: int, height: int) -> None:
            geometry[:] = [width, height]
            applied.append((width, height))

        pet.setFixedSize = _resize  # type: ignore[method-assign]
        pet.update = lambda: None  # type: ignore[method-assign]
        pet._ensure_animation_timer = lambda: None  # type: ignore[method-assign]

        full_view = Live2DPet.set_clipped_display_state(pet, 260, 0.1)
        chat_view = Live2DPet.set_clipped_display_state(pet, 260, 0.7)

        self.assertEqual(applied, [(260, 520)])
        self.assertEqual(full_view, (260, 468))
        self.assertEqual(chat_view, (260, 156))
        self.assertEqual(pet._bottom_crop, 0.0)
        self.assertEqual(pet._aspect, pet._base_aspect)

    def test_crop_is_clamped(self) -> None:
        from personai.desktop.live2d_pet import MAX_BOTTOM_CROP, Live2DPet

        pet = Live2DPet.__new__(Live2DPet)
        pet._base_aspect = 2.0
        pet._bottom_crop = 0.0
        pet._aspect = 2.0
        pet._size = 240
        pet.setFixedDisplaySize = lambda _s: None  # type: ignore[method-assign]
        pet.update = lambda: None  # type: ignore[method-assign]

        Live2DPet.set_bottom_crop(pet, 5.0)
        self.assertAlmostEqual(pet._bottom_crop, MAX_BOTTOM_CROP, msg="裁过头会把整个模型切没")

    def test_clamp_allows_tight_bust(self) -> None:
        """上限要够得着「头+肩」的紧半身像。

        全身模型头部只占顶上 20~25%,旧的 0.6 上限切出来还是「大半身被砍一刀」,
        根本到不了参考图那种规整半身像。
        """
        from personai.desktop.live2d_pet import MAX_BOTTOM_CROP, Live2DPet

        self.assertGreaterEqual(MAX_BOTTOM_CROP, 0.7)

        pet = Live2DPet.__new__(Live2DPet)
        pet._base_aspect = 2.0
        pet._bottom_crop = 0.0
        pet._aspect = 2.0
        pet._size = 240
        pet.setFixedDisplaySize = lambda _s: None  # type: ignore[method-assign]
        pet.update = lambda: None  # type: ignore[method-assign]

        Live2DPet.set_bottom_crop(pet, 0.7)
        self.assertAlmostEqual(pet._bottom_crop, 0.7, msg="0.7 必须能设进去")


if __name__ == "__main__":
    unittest.main()
