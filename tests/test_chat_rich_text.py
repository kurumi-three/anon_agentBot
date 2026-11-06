"""气泡富文本渲染 + 消息区自适应高度。

两条独立但配套的改动：

1. **富文本**：以前把 markdown 记号整个剥掉变纯文本，因为 `TextFormat` 必须
   锁死 `PlainText`（模型吐 `<div>` 时按富文本解析会吞内容）。现在改成
   「先转义、再拼自己认识的少量标签」，既恢复结构又不引入 HTML 注入面。
   流式期间仍走纯文本 —— 每 45ms 重排一篇完整 HTML 太贵。

2. **自适应高度**：原来可视区固定 170px（约 8 行），一条中等长度的回复就要
   上下翻。现在由 ChatPanel 报「最近两条气泡要多高」，PetWindow 夹在
   [CHAT_MIN_H, min(CHAT_MAX_H, 屏高×0.55)] 里自动长高；用户拖过手柄之后
   就不再自动改。
"""
from __future__ import annotations

import os
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from personai.agent.harness import HarnessRuntime
from personai.desktop import pet_window as wp  # noqa: E402
from personai.desktop.chat_panel import _Bubble
from personai.desktop.chat_rendering import markdown_to_html


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    return app if isinstance(app, QApplication) else QApplication([])


def _settle(seconds: float = 0.25) -> None:
    """让布局和延迟计时器都跑完（自适应高度走 16ms 定时器）。"""
    deadline = time.time() + seconds
    while time.time() < deadline:
        QApplication.processEvents()
        time.sleep(0.005)


class MarkdownToHtmlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = _ensure_app()

    def test_bold_and_inline_code(self) -> None:
        out = markdown_to_html("**重点**：看 `config.py`")
        self.assertIn("<b>重点</b>", out)
        self.assertIn("config.py", out)
        self.assertNotIn("**", out)
        self.assertNotIn("`", out)

    def test_inline_code_is_monospace(self) -> None:
        out = markdown_to_html("看 `x = 1` 这行")
        self.assertIn("monospace", out)
        self.assertIn("x = 1", out)

    def test_html_is_escaped_not_executed(self) -> None:
        """模型吐出的尖括号内容必须以字面文本显示 —— 这是开富文本的安全前提。"""
        out = markdown_to_html("<div>你好</div> <img src=x onerror=alert(1)>")
        self.assertIn("&lt;div&gt;你好&lt;/div&gt;", out)
        self.assertIn("&lt;img", out)
        self.assertNotIn("<div>", out)
        self.assertNotIn("<img", out)

    def test_ampersand_and_angle_escaped(self) -> None:
        out = markdown_to_html("a < b && c > d")
        self.assertIn("&lt;", out)
        self.assertIn("&amp;&amp;", out)
        self.assertIn("&gt;", out)

    def test_code_block_keeps_code_verbatim(self) -> None:
        out = markdown_to_html('看：\n```python\nx = 2**3\nprint("**not bold**")\n```\n结束')
        self.assertIn("x = 2**3", out)  # 代码里的星号不能被吃成 <b>
        self.assertIn("**not bold**", out)
        self.assertNotIn("```", out, "围栏本身要去掉")
        self.assertNotIn("python", out, "语言标注行要去掉")

    def test_code_block_preserves_leading_indent(self) -> None:
        out = markdown_to_html("```\nfor i in x:\n    print(i)\n```")
        self.assertIn("&nbsp;" * 4 + "print(i)", out)

    def test_code_block_has_background(self) -> None:
        out = markdown_to_html("```\nx\n```")
        self.assertIn("background-color", out)

    def test_bullets_and_headings(self) -> None:
        out = markdown_to_html("## 标题\n- 条目一\n  - 缩进条目")
        self.assertIn("• 条目一", out)
        self.assertIn("• 缩进条目", out)
        self.assertIn("font-size:", out, "标题要放大")
        self.assertNotIn("##", out)
        self.assertNotIn("- 条目", out)

    def test_quote_marker(self) -> None:
        out = markdown_to_html("> 引用一句话")
        self.assertIn("▎引用一句话", out)
        self.assertNotIn("&gt; 引用", out)

    def test_math_and_identifiers_untouched(self) -> None:
        self.assertEqual(markdown_to_html("数学 2 * 3 = 6"), "数学 2 * 3 = 6")
        self.assertEqual(markdown_to_html("文件 a_b_c.txt"), "文件 a_b_c.txt")

    def test_inline_code_prevents_nested_bold(self) -> None:
        out = markdown_to_html("`**not bold**` 和 **粗**")
        self.assertIn("**not bold**", out)
        self.assertIn("<b>粗</b>", out)

    def test_empty(self) -> None:
        self.assertEqual(markdown_to_html(""), "")
        self.assertEqual(markdown_to_html(None), "")  # type: ignore[arg-type]


class BubbleRichTransitionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = _ensure_app()

    def test_streaming_uses_plain_text(self) -> None:
        bubble = _Bubble("▍", "assistant")
        bubble.setText("**正在生成**的内容▍")
        self.assertEqual(bubble.textFormat(), Qt.TextFormat.PlainText)
        self.assertEqual(bubble.text(), "正在生成的内容▍")

    def test_set_rich_switches_to_rich_text(self) -> None:
        bubble = _Bubble("", "assistant")
        bubble.set_rich("**重点**")
        self.assertEqual(bubble.textFormat(), Qt.TextFormat.RichText)
        self.assertIn("<b>重点</b>", bubble.text())

    def test_rich_can_fall_back_to_streaming(self) -> None:
        """要求修正时同一气泡会被复用：富文本格式不能残留。"""
        bubble = _Bubble("", "assistant")
        bubble.set_rich("**完成**")
        bubble.setText("**新的流式**")
        self.assertEqual(bubble.textFormat(), Qt.TextFormat.PlainText)
        self.assertEqual(bubble.text(), "新的流式")

    def test_user_bubble_never_rich(self) -> None:
        bubble = _Bubble("", "user")
        bubble.set_rich("**用户打的字**")
        self.assertNotEqual(bubble.textFormat(), Qt.TextFormat.RichText)
        self.assertEqual(bubble.text(), "**用户打的字**")

    def test_plain_text_projection(self) -> None:
        bubble = _Bubble("**重点**：看 `config.py`", "assistant")
        self.assertEqual(bubble.plain_text(), "重点：看 config.py")


class AutoGrowHeightTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = _ensure_app()

    def setUp(self) -> None:
        self.pet = wp.PetWindow(harness=HarnessRuntime())
        self.pet.set_chat_visible(True)
        _settle()

    def tearDown(self) -> None:
        self.pet.close()
        self.pet.deleteLater()
        _settle(0.05)

    def _add(self, text: str, role: str) -> _Bubble:
        bubble = self.pet.chat._add_bubble(text, role)
        _settle()
        if role == "assistant":
            bubble.set_rich(text)
            self.pet.chat._emit_preferred_height()
            _settle()
        return bubble

    def test_short_message_shrinks_to_minimum(self) -> None:
        self._add("你能干嘛", "user")
        self.assertEqual(self.pet._chat_h, wp.CHAT_MIN_H)

    def test_long_reply_grows_to_fit(self) -> None:
        text = "\n".join(f"- 第 {i} 条说明文字，再补点细节" for i in range(1, 16))
        bubble = self._add(text, "assistant")
        self.assertGreater(self.pet._chat_h, wp.CHAT_DEFAULT_H)
        # 长回复应该真的一屏装下（不需要滚），否则自适应就没意义。
        # 不用 bubble.height()：它会被未完成的布局撑高，用 heightForWidth 量。
        needed = bubble.heightForWidth(bubble.maximumWidth())
        self.assertGreater(needed, wp.CHAT_DEFAULT_H, "用例本身得真的超过默认高度")
        self.assertGreaterEqual(
            self.pet._chat_h + 2,
            needed,
            "消息区高度应至少容下这条气泡",
        )

    def test_very_long_reply_is_capped(self) -> None:
        text = "\n".join(f"- 第 {i} 条说明文字，再补一些细节" for i in range(1, 60))
        self._add(text, "assistant")
        self.assertLessEqual(self.pet._chat_h, self.pet._auto_height_cap())
        self.assertLessEqual(self.pet._chat_h, wp.CHAT_MAX_H)

    def test_manual_drag_disables_auto_grow(self) -> None:
        self.pet._on_handle_drag(60)
        self.assertTrue(self.pet._chat_h_locked)
        locked = self.pet._chat_h
        self._add("\n".join(f"- 第 {i} 条" for i in range(1, 20)), "assistant")
        self.assertEqual(self.pet._chat_h, locked, "用户拖过手柄后不该被自动改回")

    def test_clear_collapses_back(self) -> None:
        self._add("\n".join(f"- 第 {i} 条" for i in range(1, 15)), "assistant")
        self.assertGreater(self.pet._chat_h, wp.CHAT_MIN_H)
        self.pet.chat._clear_messages()
        _settle()
        self.assertEqual(self.pet._chat_h, wp.CHAT_MIN_H)

    def test_bubble_measure_uses_current_text_not_stale_height(self) -> None:
        """流式刚设完文本时 height() 还是旧值，必须用 heightForWidth 量。"""
        bubble = self._add("短", "assistant")
        short_needed = self.pet.chat._preferred_view_height()
        bubble.set_rich("\n".join(f"- 第 {i} 条" for i in range(1, 12)))
        long_needed = self.pet.chat._preferred_view_height()
        self.assertGreater(long_needed, short_needed)


class SpriteDistanceTests(unittest.TestCase):
    """消息区与立绘之间的死白：曾经有 58px 纯空白，桌宠看着离对话很远。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls._app = _ensure_app()

    def setUp(self) -> None:
        self.pet = wp.PetWindow(harness=HarnessRuntime())
        self.pet.set_chat_visible(True)
        _settle()

    def tearDown(self) -> None:
        self.pet.close()
        self.pet.deleteLater()
        _settle(0.05)

    def test_message_area_touches_sprite_host(self) -> None:
        gap = self.pet._sprite_host.y() - self.pet._msg_area.geometry().bottom() - 1
        self.assertEqual(gap, 0, "消息区底边应紧贴立绘控件顶边")

    def test_badge_row_collapses_while_chatting(self) -> None:
        self.assertEqual(self.pet._sprite_grid.rowMinimumHeight(0), 0)
        self.assertFalse(self.pet.badge.isVisible())

    def test_sprite_viewport_starts_at_host_top(self) -> None:
        self.assertEqual(self.pet._sprite_viewport.y(), 0)


if __name__ == "__main__":
    unittest.main()
