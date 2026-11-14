"""Markdown / LaTeX → QQ 友好纯文本的出口转换。

QQ 手机端不渲染 Markdown 和 LaTeX：`**加粗**` 以星号原样显示，
`\\frac{\\sqrt{\\pi}}{2}` 完全不可读。提示词只能引导模型「别用格式」，
但模型（尤其 deepseek）输出格式符号是本能，引导不保证听。转换器放在
发送出口（enqueue 之前）做兜底：无论模型输出什么，到手机上一定是干净
的纯文本。

设计原则「保信息、去噪音」：
- 能无损转的（加粗、行内码、标题井号、常见 LaTeX 符号）直接转；
- 转不动的（矩阵、多行对齐等复杂 LaTeX）保留原样——用户至少知道是什么，
  还能复制到别处渲染；绝不丢内容。
- 代码块内部不做任何转换：代码里的 `*` 和 `\\` 是字面内容，动了就是破坏。
"""
from __future__ import annotations

import re

# 常见 LaTeX 命令 → Unicode。只覆盖日常聊天会出现的符号，
# 不追求完整——几百个命令维护不动，95% 覆盖来自这 30 个。
_LATEX_SIMPLE: list[tuple[str, str]] = [
    (r"\times", "×"), (r"\cdot", "·"), (r"\div", "÷"), (r"\pm", "±"),
    (r"\leq", "≤"), (r"\le", "≤"), (r"\geq", "≥"), (r"\ge", "≥"),
    (r"\neq", "≠"), (r"\approx", "≈"), (r"\equiv", "≡"), (r"\sim", "~"),
    (r"\infty", "∞"), (r"\partial", "∂"), (r"\nabla", "∇"),
    (r"\rightarrow", "→"), (r"\to", "→"), (r"\leftarrow", "←"),
    (r"\Rightarrow", "⇒"), (r"\Leftrightarrow", "⇔"), (r"\mapsto", "↦"),
    (r"\in", "∈"), (r"\notin", "∉"), (r"\subset", "⊂"), (r"\subseteq", "⊆"),
    (r"\cup", "∪"), (r"\cap", "∩"), (r"\forall", "∀"), (r"\exists", "∃"),
    (r"\deg", "°"),
]

_GREEK = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε",
    "zeta": "ζ", "eta": "η", "theta": "θ", "iota": "ι", "kappa": "κ",
    "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ", "pi": "π", "rho": "ρ",
    "sigma": "σ", "tau": "τ", "upsilon": "υ", "phi": "φ", "chi": "χ",
    "psi": "ψ", "omega": "ω", "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ",
    "Lambda": "Λ", "Xi": "Ξ", "Pi": "Π", "Sigma": "Σ", "Phi": "Φ",
    "Psi": "Ψ", "Omega": "Ω",
}

# 上下标 0-9：x^{2} → x²。超过一位或字母保持原样（¹²³ 只到 ⁹，
# 字母上标更难看懂，宁可 x^n）。
_SUP = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")
_SUB = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")

_CODE_BLOCK_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_BOLD_RE = re.compile(r"\*\*([^*\n]+)\*\*|__([^_\n]+)__")
_ITALIC_RE = re.compile(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])|(?<![\w_])_([^_\n]+)_(?![\w_])")
_STRIKE_RE = re.compile(r"~~([^~\n]+)~~")
_LINK_RE = re.compile(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)")
_IMAGE_RE = re.compile(r"!\[([^\]\n]*)\]\(([^)\s]+)\)")
_HEADING_RE = re.compile(r"^#{1,6}\s+", re.MULTILINE)
_MATH_DELIM_RE = re.compile(r"\$\$([^$]+)\$\$|\$([^$\n]+)\$|\\\((.+?)\\\)|\\\[(.+?)\\\]", re.DOTALL)
_FRAC_RE = re.compile(r"\\frac\{([^{}]+)\}\{([^{}]+)\}")
_SQRT_RE = re.compile(r"\\sqrt\{([^{}]+)\}")
_SUP_RE = re.compile(r"\^\{([^{}]+)\}")
_SUB_RE = re.compile(r"_\{([^{}]+)\}")
_LEFT_RIGHT_RE = re.compile(r"\\left|\\right")
# 裸上/下标：mc^2 → mc²、x_1 → x₁（单字符才转，^ab 保持原样）
_BARE_SUP_RE = re.compile(r"\^(\d)(?!\d)")
_BARE_SUB_RE = re.compile(r"(?<=[a-zA-Z0-9)])_([0-9])")


def _frac(num: str, den: str) -> str:
    """a/b：分子含运算符才加括号；分母只有单字符时不加（a/(c) 比 (a+b)/(c) 难看）。"""
    num_out = f"({num})" if any(c in num for c in "+- ") else num
    den_out = f"({den})" if any(c in den for c in "+- ") or len(den) > 1 else den
    return f"{num_out}/{den_out}"


def _convert_math_segment(text: str) -> str:
    """转换一段（已剥离代码块的）LaTeX 公式为可读纯文本。"""
    for raw, char in _LATEX_SIMPLE:
        text = text.replace(raw, char)
    text = re.sub(r"\\([a-zA-Z]+)", lambda m: _GREEK.get(m.group(1), m.group(0)), text)
    # 分式/根号：一层即可（嵌套的留下层原样，可读性已够）
    for _ in range(2):
        text = _FRAC_RE.sub(lambda m: _frac(m.group(1), m.group(2)), text)
        text = _SQRT_RE.sub(lambda m: f"√({m.group(1)})" if len(m.group(1)) > 1 else f"√{m.group(1)}", text)
    # 单字符上下标转 Unicode；多字符加括号
    text = _SUP_RE.sub(lambda m: m.group(1).translate(_SUP) if len(m.group(1)) <= 1
                       else f"^{m.group(1)}", text)
    text = _SUB_RE.sub(lambda m: m.group(1).translate(_SUB) if len(m.group(1)) <= 1
                       else f"_{m.group(1)}", text)
    text = _SUP_RE.sub(lambda m: f"^{m.group(1)}", text)
    text = _SUB_RE.sub(lambda m: f"_{m.group(1)}", text)
    # 常见结构的收尾
    text = _LEFT_RIGHT_RE.sub("", text)
    text = _BARE_SUP_RE.sub(lambda m: m.group(1).translate(_SUP), text)
    text = _BARE_SUB_RE.sub(lambda m: m.group(1).translate(_SUB), text)
    text = text.replace(r"\,", " ").replace(r"\;", " ").replace(r"\ ", " ")
    text = text.replace(r"\lim", "lim").replace(r"\log", "log")
    text = text.replace(r"\sin", "sin").replace(r"\cos", "cos").replace(r"\tan", "tan")
    # 残留的 $ 定界符去掉（公式内容已就地转换）
    return text


def _convert_markdown(text: str) -> str:
    """把（非代码块部分的）Markdown 转成 QQ 友好纯文本。"""
    # 图片先转链接文本，避免链接转换把 ![] 误处理
    text = _IMAGE_RE.sub(lambda m: f"[图片] {m.group(2)}", text)
    text = _LINK_RE.sub(lambda m: f"{m.group(1)}：{m.group(2)}", text)
    text = _BOLD_RE.sub(lambda m: m.group(1) or m.group(2), text)
    text = _ITALIC_RE.sub(lambda m: m.group(1) or m.group(2), text)
    text = _STRIKE_RE.sub(lambda m: m.group(1), text)
    # 标题井号去掉；列表 -、编号 1. 在 QQ 里看着自然，保留
    text = _HEADING_RE.sub("", text)
    # 引用块 > 保留（视觉上仍有层级感）
    return text


def to_qq_text(text: str) -> str:
    """模型输出 → QQ 私聊纯文本。入口单一，失败时原样返回（宁丑勿丢）。"""
    if not text:
        return text
    try:
        # 1) 保护代码块：内部是字面内容，不做任何转换
        blocks: list[str] = []

        def _stash(match: re.Match) -> str:
            blocks.append(match.group(0))
            return f"\x00{len(blocks) - 1}\x00"

        text = _CODE_BLOCK_RE.sub(_stash, text)
        # 2) 行内代码同样保护（内容原样，只去定界符在后面统一做）
        inline: list[str] = []

        def _stash_inline(match: re.Match) -> str:
            inline.append(match.group(1))
            return f"\x01{len(inline) - 1}\x01"

        text = _INLINE_CODE_RE.sub(_stash_inline, text)
        # 3) 公式段转换（含 $...$ 定界符的剥离）
        text = _MATH_DELIM_RE.sub(
            lambda m: _convert_math_segment(next(g for g in m.groups() if g is not None)), text)
        # 4) Markdown 排版转换
        text = _convert_markdown(text)
        # 5) 还原代码块与行内码（行内码只去反引号）
        text = re.sub(r"\x00(\d+)\x00", lambda m: blocks[int(m.group(1))], text)
        text = re.sub(r"\x01(\d+)\x01", lambda m: inline[int(m.group(1))], text)
        return text
    except Exception:
        # 转换器自身有 bug 也不能挡消息：原样发出去，完整内容在桌宠空间
        return text