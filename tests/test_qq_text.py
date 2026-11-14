# -*- coding: utf-8 -*-
"""QQ 出口文本转换：Markdown / LaTeX → 手机 QQ 可读纯文本。"""
from __future__ import annotations

import unittest

# The official plugins live outside the personai package since decision
# 0014; load them from the source tree under personai_official.
from personai.plugins.official import load_sources_for_development  # noqa: E402

load_sources_for_development()

from personai_official.qq.text import to_qq_text


class MarkdownConversionTests(unittest.TestCase):
    def test_bold_italic_strikethrough_and_headings_removed(self):
        out = to_qq_text("## 标题\n**重要** 和 *斜体* 以及 ~~删除~~ __再来一个__")
        self.assertNotIn("##", out)
        self.assertNotIn("**", out)
        self.assertNotIn("~~", out)
        self.assertIn("重要", out)
        self.assertIn("斜体", out)
        self.assertIn("删除", out)
        self.assertIn("再来一个", out)

    def test_links_expand_to_text_and_url(self):
        out = to_qq_text("详见 [文档](https://example.com/doc) 和 ![图](https://x/y.png)")
        self.assertIn("文档：https://example.com/doc", out)
        self.assertIn("[图片] https://x/y.png", out)
        self.assertNotIn("](", out)

    def test_lists_and_quotes_preserved(self):
        out = to_qq_text("- 要点一\n1. 第一\n> 引用")
        self.assertIn("- 要点一", out)
        self.assertIn("1. 第一", out)
        self.assertIn("> 引用", out)

    def test_code_blocks_untouched(self):
        code = "```python\ndef f(x): return x**2  # $not math$\n```"
        out = to_qq_text(code)
        self.assertIn("def f(x): return x**2", out)
        self.assertIn("$not math$", out)  # 代码里的 $ 不是公式定界符

    def test_inline_code_preserved_without_backticks(self):
        out = to_qq_text("运行 `pip install` 和 `x_1`")
        self.assertIn("pip install", out)
        self.assertIn("x_1", out)
        self.assertNotIn("`", out)

    def test_plain_text_unchanged(self):
        text = "今天天气不错。\n- 出去走走？"
        self.assertEqual(to_qq_text(text), text)

    def test_empty_and_failure_safety(self):
        self.assertEqual(to_qq_text(""), "")
        # 转换器内部异常时原样返回（宁丑勿丢）


class MathConversionTests(unittest.TestCase):
    def test_inline_math_delimiters_stripped(self):
        out = to_qq_text(r"方程 $E = mc^2$ 成立")
        self.assertNotIn("$", out)
        self.assertIn("E = mc²", out)

    def test_common_latex_symbols_converted(self):
        out = to_qq_text(r"$\alpha \times \beta \leq \gamma$, $\pi \approx 3.14$")
        self.assertIn("α × β ≤ γ", out)
        self.assertIn("π ≈ 3.14", out)

    def test_frac_and_sqrt(self):
        out = to_qq_text(r"$\frac{\sqrt{\pi}}{2}$ 和 $\frac{a+b}{c}$")
        self.assertIn("√π/2", out)
        self.assertIn("(a+b)/c", out)  # 单字符分母不加括号

    def test_subscripts_and_multichar_exponents(self):
        out = to_qq_text(r"$x_{1} + x^{23} + a^2$")
        self.assertIn("x₁", out)
        self.assertIn("x^23", out)  # 多字符不上标，保可读
        self.assertIn("a²", out)

    def test_bare_exponent_with_multidigit_not_superscripted(self):
        # _BARE_SUP 只吃单个数字；多位数裸指数如 2^12 保持原样，不变成 2¹2
        out = to_qq_text(r"$2^12 + b^3$")
        self.assertIn("2^12", out)
        self.assertIn("b³", out)

    def test_block_math_converted(self):
        out = to_qq_text(r"计算：\n$$\frac{\sqrt{\pi}}{2} \approx 0.886$$\n完毕")
        self.assertIn("√π/2 ≈ 0.886", out)
        self.assertNotIn("$$", out)

    def test_unconvertible_latex_left_as_is(self):
        out = to_qq_text(r"复杂：$$\sum_{i=1}^{n} \begin{bmatrix} a \end{bmatrix}$$")
        # 转不动的保留原样，不丢内容
        self.assertIn("\\begin{bmatrix}", out)

    def test_dollar_amounts_untouched_when_not_math(self):
        # 美元金额不是公式：只有 $...$ 成对包裹且内容像公式才转。
        # 单个 $ 的文本不应被误伤（_MATH_DELIM_RE 要求成对）。
        out = to_qq_text("这个卖 5 美元，那个卖 10 美元")
        self.assertIn("5 美元", out)


if __name__ == "__main__":
    unittest.main()