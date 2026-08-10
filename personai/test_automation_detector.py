"""galgame_detector 纯逻辑单测：状态判定与坐标换算。

这里刻意不碰 OCR 引擎和真窗口——构造 OCRResult 直接喂进去，所以在没装
paddlepaddle、非 Windows 的环境也能跑。重点验证两件容易回归的事：
  1. 阈值是按画面比例算的（换分辨率不能失效）
  2. 返回的点击坐标落在画面内且语义正确
"""
from __future__ import annotations

import unittest

from personai.automation.galgame_detector import (
    detect_choices,
    detect_dialogue_box,
    detect_game_state,
    detect_stuck,
    scale_ocr_to_window,
    scale_targets_to_window,
)
from personai.automation.types import OCRResult


def _block(text: str, x: int, y: int, w: int = 120, h: int = 24, conf: float = 0.95):
    return OCRResult(text=text, confidence=conf, bbox=(x, y, w, h))


class DialogueDetectionTest(unittest.TestCase):
    def test_long_bottom_text_is_dialogue(self) -> None:
        # 1280x720：底部一段长台词
        blocks = [_block("我一直在等你说出那句话，不过现在也不算太晚。", 120, 600, 900, 30)]
        target = detect_dialogue_box("", blocks, frame_width=1280, frame_height=720)
        self.assertIsNotNone(target)
        assert target is not None
        self.assertEqual(target.x, 640)
        self.assertGreater(target.y, 720 * 0.7)
        self.assertLess(target.y, 720)

    def test_same_layout_scales_to_4k(self) -> None:
        # 同样的「底部长文本」布局放到 3840x2160，比例阈值应仍然命中
        blocks = [_block("我一直在等你说出那句话。", 360, 1800, 2700, 90)]
        target = detect_dialogue_box("", blocks, frame_width=3840, frame_height=2160)
        self.assertIsNotNone(target)
        assert target is not None
        self.assertEqual(target.x, 1920)
        self.assertGreater(target.y, 2160 * 0.7)

    def test_top_short_text_is_not_dialogue(self) -> None:
        blocks = [_block("存档", 40, 30, 60, 20)]
        self.assertIsNone(
            detect_dialogue_box("", blocks, frame_width=1280, frame_height=720)
        )

    def test_vision_hint_alone_can_trigger(self) -> None:
        target = detect_dialogue_box(
            "画面底部有一个对话框，角色正在说话", [], frame_width=1280, frame_height=720
        )
        self.assertIsNotNone(target)

    def test_nameplate_at_bottom_is_dialogue(self) -> None:
        # 实测：台词未出/艺术字读不到，但底部名牌「索菲亚」+ REC/VOICE 在
        blocks = [
            _block("REC", 579, 1075, 39, 23),
            _block("索菲亚", 711, 1066, 176, 74),
            _block("VOICE", 657, 1076, 53, 22),
        ]
        target = detect_dialogue_box(
            "", blocks, frame_width=2048, frame_height=1152
        )
        self.assertIsNotNone(target)
        state, meta = detect_game_state(
            "", blocks, frame_width=2048, frame_height=1152
        )
        self.assertEqual(state, "dialogue")
        self.assertIn("continue_button", meta)

    def test_rec_voice_alone_is_not_dialogue(self) -> None:
        # 只有装饰字、没有角色名 → 不能当对话
        blocks = [
            _block("REC", 579, 1075, 39, 23),
            _block("VOICE", 657, 1076, 53, 22),
        ]
        self.assertIsNone(
            detect_dialogue_box("", blocks, frame_width=2048, frame_height=1152)
        )

    def test_short_quoted_line_is_dialogue(self) -> None:
        # 实机 OCR（《次元错位恋人》2560x1440）：短台词「……是吗？」只有 7 字，
        # 名牌「樱」在 y≈0.74（没到 NAMEPLATE_TOP_RATIO=0.88）且只 1 字。
        # 旧的 DIALOGUE_TEXT_MIN=8 把这种停顿/疑问短句挡掉 → 判 unknown，
        # 自动游玩就停在这里推不动。短引号句在 galgame 里非常常见，必须认。
        blocks = [
            _block("REC", 579, 1074, 39, 24),
            _block("VOICE", 655, 1071, 56, 29),
            _block("MENU", 2443, 1393, 89, 36),
            _block("樱", 698, 1069, 85, 66),
            _block("「……是吗？」", 570, 1160, 347, 87),
        ]
        state, meta = detect_game_state(
            "", blocks, frame_width=2560, frame_height=1440
        )
        self.assertEqual(state, "dialogue")
        self.assertIn("continue_button", meta)


class ChoiceDetectionTest(unittest.TestCase):
    def test_evenly_spaced_options(self) -> None:
        blocks = [
            _block("去图书馆找她", 500, 300),
            _block("回教室睡觉", 500, 360),
            _block("先去天台看看", 500, 420),
        ]
        choices = detect_choices(blocks, frame_width=1280, frame_height=720)
        self.assertEqual(len(choices), 3)
        # 按 y 升序，且点击点落在各自 bbox 中心
        self.assertEqual([c[0] for c in choices][0], "去图书馆找她")
        first_target = choices[0][1]
        self.assertEqual(first_target.x, 500 + 120 // 2)
        self.assertEqual(first_target.y, 300 + 24 // 2)

    def test_rec_voice_not_treated_as_choices(self) -> None:
        # 对话 UI 装饰字在底部，绝不能当成剧情选项
        blocks = [
            _block("REC", 579, 1075, 39, 23),
            _block("索菲亚", 711, 1066, 176, 74),
            _block("VOICE", 657, 1076, 53, 22),
        ]
        choices = detect_choices(blocks, frame_width=2048, frame_height=1152)
        self.assertEqual(choices, [])
        state, _ = detect_game_state("", blocks, frame_width=2048, frame_height=1152)
        self.assertEqual(state, "dialogue")

    def test_nameplate_plus_real_dialogue_body_is_not_choice(self) -> None:
        # 实机 OCR（《次元错位恋人》2560x1440）：名牌「清枫」在 y≈0.74，
        # 正下方一句底部台词（13 字、宽 705）。两者纵向排列、间距均匀，
        # 旧逻辑会把它们当成 2 个选项——但这是对话，不是选项。
        blocks = [
            _block("REC", 579, 1073, 40, 24),
            _block("清枫", 713, 1066, 123, 69),
            _block("VOICE", 655, 1070, 56, 28),
            _block("「连这份骄傲，你都丢掉了吗」", 573, 1166, 705, 76),
            _block("MENU", 2444, 1394, 87, 33),
        ]
        choices = detect_choices(blocks, frame_width=2560, frame_height=1440)
        self.assertEqual(choices, [])
        state, meta = detect_game_state(
            "", blocks, frame_width=2560, frame_height=1440
        )
        self.assertEqual(state, "dialogue")
        self.assertIn("continue_button", meta)

    def test_uneven_spacing_rejected(self) -> None:
        # 间距极不均匀 → 更像正文散字，不当成选项
        blocks = [
            _block("选项甲", 500, 300),
            _block("选项乙", 500, 316),
            _block("选项丙", 500, 560),
        ]
        self.assertEqual(detect_choices(blocks, frame_width=1280, frame_height=720), [])

    def test_choices_win_over_dialogue(self) -> None:
        blocks = [
            _block("去图书馆找她", 500, 300),
            _block("回教室睡觉", 500, 360),
            _block("这是一句很长的底部台词用来干扰判定的内容", 120, 620, 900, 30),
        ]
        state, meta = detect_game_state(
            "", blocks, frame_width=1280, frame_height=720
        )
        self.assertEqual(state, "choice")
        self.assertEqual(len(meta["choices"]), 2)

    def test_short_dialogue_7chars_is_dialogue(self) -> None:
        """短台词（7字：「……是吗？」）+ 名牌 + UI 噪音 → dialogue，不是 unknown。
        实机 case：round 2 点击后，游戏推进到短台词帧，旧阈值（8字）漏判。
        """
        blocks = [
            _block("REC", 579, 1074, 39, 24),
            _block("VOICE", 655, 1071, 56, 29),
            _block("樱", 698, 1069, 85, 66),  # 名牌 1字
            _block("「……是吗？」", 570, 1160, 347, 87),  # 台词 7字
            _block("MENU", 2443, 1393, 89, 36),
        ]
        state, meta = detect_game_state(
            "", blocks, frame_width=2048, frame_height=1152
        )
        self.assertEqual(state, "dialogue")
        self.assertIn("continue_button", meta)


class GameStateTest(unittest.TestCase):
    def test_menu_detected_by_keywords(self) -> None:
        blocks = [
            _block("GAMESTART", 40, 200, 200, 40),
            _block("DATALOAD", 40, 280, 200, 40),
            _block("CONTINUE", 40, 120, 200, 40),
        ]
        state, _ = detect_game_state("", blocks, frame_width=1280, frame_height=720)
        self.assertEqual(state, "menu")

    def test_config_noise_is_not_menu(self) -> None:
        # 旧规则会把 "claude config" / 单独 SYSTEM 误判成菜单
        blocks = [
            _block("Using provider-specific claude config", 100, 200, 400, 20),
            _block("SYSTEM", 40, 600, 80, 20),
        ]
        state, _ = detect_game_state("", blocks, frame_width=1280, frame_height=720)
        self.assertNotEqual(state, "menu")

    def test_cg_from_vision_when_no_text(self) -> None:
        state, _ = detect_game_state(
            "全屏插画，没有文字框", [], frame_width=1280, frame_height=720
        )
        self.assertEqual(state, "cg")

    def test_unknown_when_nothing_matches(self) -> None:
        state, _ = detect_game_state("", [], frame_width=1280, frame_height=720)
        self.assertEqual(state, "unknown")


class StuckDetectionTest(unittest.TestCase):
    def test_repeated_unknown_is_stuck(self) -> None:
        self.assertTrue(detect_stuck(["unknown"] * 10))

    def test_repeated_dialogue_is_not_stuck(self) -> None:
        # 对话可以合理地连续停留（用户在读字），不算卡死
        self.assertFalse(detect_stuck(["dialogue"] * 10))

    def test_short_history_is_not_stuck(self) -> None:
        self.assertFalse(detect_stuck(["unknown"] * 3))

    def test_mixed_history_is_not_stuck(self) -> None:
        history = ["unknown"] * 9 + ["dialogue"]
        self.assertFalse(detect_stuck(history))


class ScaleOcrTest(unittest.TestCase):
    def test_scales_bbox_when_dpi_differs(self) -> None:
        # 物理截图 2560x1440 上，名牌约在高度 92.5% 处
        blocks = [_block("索菲亚", 889, 1332, 220, 92)]
        scaled = scale_ocr_to_window(
            blocks, image_size=(2560, 1440), window_size=(2048, 1152)
        )
        x, y, w, h = scaled[0].bbox
        self.assertEqual(x, int(889 * 2048 / 2560))
        self.assertEqual(y, int(1332 * 1152 / 1440))
        self.assertGreaterEqual(y / 1152, 0.88)
        state, meta = detect_game_state(
            "", scaled, frame_width=2048, frame_height=1152
        )
        self.assertEqual(state, "dialogue")
        btn = meta["continue_button"]
        self.assertLess(btn.x, 2048)
        self.assertLess(btn.y, 1152)
        self.assertGreaterEqual(btn.x, 0)
        self.assertGreaterEqual(btn.y, 0)

    def test_no_copy_when_same_size(self) -> None:
        blocks = [_block("台词在这里足够长了", 100, 600, 400, 30)]
        scaled = scale_ocr_to_window(
            blocks, image_size=(1280, 720), window_size=(1280, 720)
        )
        self.assertEqual(scaled[0].bbox, blocks[0].bbox)

    def test_scale_targets_clamps_to_window(self) -> None:
        # 在截图坐标系判定后，目标点按窗口尺寸缩放并钳制
        blocks = [_block("索菲亚", 889, 1332, 220, 92)]
        state, meta = detect_game_state(
            "", blocks, frame_width=2560, frame_height=1440
        )
        self.assertEqual(state, "dialogue")
        mapped = scale_targets_to_window(
            meta, image_size=(2560, 1440), window_size=(2048, 1152)
        )
        btn = mapped["continue_button"]
        self.assertGreaterEqual(btn.x, 0)
        self.assertGreaterEqual(btn.y, 0)
        self.assertLess(btn.x, 2048)
        self.assertLess(btn.y, 1152)


if __name__ == "__main__":
    unittest.main()
