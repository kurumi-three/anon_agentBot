"""气泡显示前把 markdown 记号剥掉。

背景:QLabel 只认 HTML 不认 markdown,`**粗体**` 本来就会原样显示;而
TextFormat 必须锁死 PlainText,因为模型偶尔吐出 `<div>` 这类尖括号内容时,
按富文本解析会吞内容。两者叠加的结果就是满屏星号和反引号。

这里是纯函数测试加一条接线测试。**刻意保留换行**:分条和段落是模型的表达
结构,压成一行就全毁了(朗读那条路才需要压行,见 voice.tts_text)。
"""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from personai.desktop.chat_panel import _Bubble, clean_markdown_for_display  # noqa: E402


class CleanMarkdownTests(unittest.TestCase):
    def test_strips_bold_inline_code_and_bullets(self) -> None:
        text = (
            "分三类：\n\n"
            "**1. 你手动放进去的**——`knowledge/` 目录下的笔记。\n\n"
            "**2. 我主动写入的**——三个工具：\n"
            "- `save_memory`：存长期记忆\n"
            "- `learn_skill`：提炼技能\n\n"
            "补充：**我不会静默改知识库**。"
        )
        out = clean_markdown_for_display(text)
        self.assertNotIn("**", out)
        self.assertNotIn("`", out)
        self.assertIn("1. 你手动放进去的——knowledge/ 目录下的笔记。", out)
        self.assertIn("• save_memory：存长期记忆", out)
        self.assertIn("补充：我不会静默改知识库。", out)

    def test_keeps_line_structure(self) -> None:
        """分条结构必须留着,不能像朗读那样压成一行。"""
        out = clean_markdown_for_display("第一行\n第二行\n\n第三段")
        self.assertEqual(out, "第一行\n第二行\n\n第三段")

    def test_code_block_is_left_alone(self) -> None:
        out = clean_markdown_for_display(
            "看这段：\n```python\nx = 2**3\nprint(\"**not bold**\")\n```\n结束"
        )
        self.assertIn("x = 2**3", out)
        self.assertIn('print("**not bold**")', out)
        self.assertNotIn("```", out, "围栏本身要去掉")
        self.assertNotIn("python\n", out, "语言标注行要去掉")

    def test_does_not_mangle_math_or_identifiers(self) -> None:
        """单个星号是乘法、下划线是文件名的一部分,都不能碰。"""
        self.assertEqual(
            clean_markdown_for_display("数学 2 * 3 = 6"), "数学 2 * 3 = 6"
        )
        self.assertEqual(
            clean_markdown_for_display("文件 a_b_c.txt 不该动"), "文件 a_b_c.txt 不该动"
        )

    def test_links_and_images_become_their_text(self) -> None:
        out = clean_markdown_for_display(
            "见 [文档](https://x.com/a) 和 ![图](https://x.com/b.png)"
        )
        self.assertEqual(out, "见 文档 和 图")

    def test_headings_and_quotes_lose_their_markers(self) -> None:
        out = clean_markdown_for_display("## 二级标题\n> 引用一句话")
        self.assertEqual(out, "二级标题\n引用一句话")

    def test_italic_and_strikethrough(self) -> None:
        out = clean_markdown_for_display("这是 *斜体* 和 ~~删除线~~")
        self.assertEqual(out, "这是 斜体 和 删除线")

    def test_ordered_list_keeps_its_numbers(self) -> None:
        out = clean_markdown_for_display("1. 第一步\n2. 第二步")
        self.assertEqual(out, "1. 第一步\n2. 第二步")

    def test_plain_text_is_untouched(self) -> None:
        plain = "就是一句普通的话，没有记号。"
        self.assertEqual(clean_markdown_for_display(plain), plain)

    def test_empty_input(self) -> None:
        self.assertEqual(clean_markdown_for_display(""), "")
        self.assertEqual(clean_markdown_for_display(None), "")  # type: ignore[arg-type]


class BubbleAppliesCleaningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_assistant_bubble_shows_clean_text(self) -> None:
        bubble = _Bubble("**重点**：看 `config.py`", "assistant")
        self.assertEqual(bubble.text(), "重点：看 config.py")

    def test_user_bubble_is_left_verbatim(self) -> None:
        """用户自己打的字原样保留,剥掉等于改了他的输入。"""
        raw = "**这是我要它保留的**"
        self.assertEqual(_Bubble(raw, "user").text(), raw)

    def test_streaming_update_is_also_cleaned(self) -> None:
        bubble = _Bubble("▍", "assistant")
        bubble.setText("**正在生成**的内容▍")
        self.assertEqual(bubble.text(), "正在生成的内容▍")

    def test_format_still_plain_text(self) -> None:
        # 剥记号不等于开富文本:尖括号内容仍必须原样显示
        from PySide6.QtCore import Qt

        bubble = _Bubble("<div>你好</div>", "assistant")
        self.assertEqual(bubble.textFormat(), Qt.TextFormat.PlainText)
        self.assertEqual(bubble.text(), "<div>你好</div>")


if __name__ == "__main__":
    unittest.main()
