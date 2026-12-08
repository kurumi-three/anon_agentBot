"""Pure text/HTML projection for chat bubbles; no Qt dependencies."""
import html
import re

_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_MD_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_MD_BOLD_RE = re.compile(r"\*\*(.+?)\*\*", re.S)
_MD_STRIKE_RE = re.compile(r"~~(.+?)~~", re.S)
_MD_ITALIC_STAR_RE = re.compile(r"(?<!\*)\*(?!\s)([^*\n]+?)(?<!\s)\*(?!\*)")
_MD_ITALIC_UNDER_RE = re.compile(r"(?<![A-Za-z0-9_])_(?!\s)([^_\n]+?)(?<!\s)_(?![A-Za-z0-9_])")
_MD_HEADING_RE = re.compile(r"^(\s{0,3})#{1,6}\s+", re.M)
_MD_QUOTE_RE = re.compile(r"^(\s{0,3})>\s?", re.M)
_MD_BULLET_RE = re.compile(r"^(\s*)[-*+]\s+", re.M)


def compact_label(text: str, limit: int) -> str:
    """状态栏里的单行摘要：空白压成一个空格，超长截断加省略号。"""
    value = " ".join((text or "").split())
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 3)] + "..."


def clean_markdown_for_display(text: str) -> str:
    """把 markdown 记号剥成干净纯文本,**保留换行**。

    和 voice.tts_text 同源但用途不同:朗读要把内容压成一行,气泡是视觉的,
    分条和段落结构必须留着,否则模型辛苦分好的条全会挤成一坨。

    代码块整体保留原样(包括其中的星号),只去掉围栏那一行;其余按行处理。
    """
    parts = re.split(r"(```.*?```)", str(text or ""), flags=re.S)
    out: list[str] = []
    for part in parts:
        if part.startswith("```"):
            inner = part[3:].rsplit("```", 1)[0]
            # 去掉 ```python 这类语言标注行,代码本身一字不动
            if "\n" in inner:
                inner = inner.split("\n", 1)[1]
            out.append(inner.rstrip("\n"))
        else:
            out.append(_clean_markdown_prose(part))
    return "".join(out)


def _clean_markdown_prose(text: str) -> str:
    t = _MD_INLINE_CODE_RE.sub(r"\1", text)
    t = _MD_IMAGE_RE.sub(r"\1", t)
    t = _MD_LINK_RE.sub(r"\1", t)
    t = _MD_BOLD_RE.sub(r"\1", t)
    t = _MD_STRIKE_RE.sub(r"\1", t)
    t = _MD_ITALIC_STAR_RE.sub(r"\1", t)
    t = _MD_ITALIC_UNDER_RE.sub(r"\1", t)
    t = _MD_HEADING_RE.sub(r"\1", t)   # ## 标题 → 标题
    t = _MD_QUOTE_RE.sub(r"\1", t)     # > 引用 → 引用
    t = _MD_BULLET_RE.sub(r"\1• ", t)  # - 条目 → • 条目
    return t


# —— 富文本渲染 ——
# 先转义、再拼自己认识的标签。“先转义”是硬约束：模型吐出的 <div>/<img> 必须
# 作为字面文本显示，否则等于把未清洗的 HTML 直接塞进渲染器（旧实现为此把
# TextFormat 锁死在 PlainText，代价是满屏星号反引号）。
_CODE_BLOCK_RE = re.compile(r"(```.*?```)", re.S)
# 行内代码先换成哨兵，免得其中内容被后面的粗体/斜体规则二次处理
_CODE_SENTINEL = "\x00code\x00{i}\x00"
_HEADING_LINE_RE = re.compile(r"^(\s{0,3})(#{1,6})\s+(.*)$")
_QUOTE_LINE_RE = re.compile(r"^\s{0,3}>\s?(.*)$")
_BULLET_LINE_RE = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_INLINE_CODE_STYLE = (
    'font-family:Consolas,Menlo,monospace; color:#c9d7ff;'
)


def _inline_html(raw: str) -> str:
    """行内 markdown → 受控 HTML。调用前**必须已转义**。"""
    codes: list[str] = []

    def _stash(match: re.Match) -> str:
        codes.append(match.group(1))
        return _CODE_SENTINEL.format(i=len(codes) - 1)

    s = _MD_INLINE_CODE_RE.sub(_stash, raw)
    # 链接/图片只留文字，和纯文本路径保持一致（桌宠不提供点击跳转）
    s = _MD_IMAGE_RE.sub(r"\1", s)
    s = _MD_LINK_RE.sub(r"\1", s)
    s = _MD_BOLD_RE.sub(r"<b>\1</b>", s)
    s = _MD_STRIKE_RE.sub(r"<s>\1</s>", s)
    s = _MD_ITALIC_STAR_RE.sub(r"<i>\1</i>", s)
    s = _MD_ITALIC_UNDER_RE.sub(r"<i>\1</i>", s)
    for index, code in enumerate(codes):
        s = s.replace(
            _CODE_SENTINEL.format(i=index),
            f'<span style="{_INLINE_CODE_STYLE}">{code}</span>',
        )
    return s


def _inline_line(raw_line: str) -> str:
    """一行正文：先转义再走行内规则。转义必须在识别结构之后。"""
    return _inline_html(html.escape(raw_line, quote=False))


def _code_block_html(body: str) -> str:
    """代码块：逐行 <div>，保留缩进但允许折行。

    不用 <pre>：QTextDocument 里 white-space:pre 不折行，长行会被直接裁掉，
    而气泡只有 300px 宽。这里把行首空格换成 &nbsp; 保住缩进，其余照常折。
    """
    lines: list[str] = []
    for line in body.split("\n"):
        escaped = html.escape(line, quote=False)
        stripped = escaped.lstrip(" ")
        indent = len(escaped) - len(stripped)
        lines.append("&nbsp;" * indent + stripped if stripped else "&nbsp;")
    inner = "<br>".join(lines)
    return (
        '<div style="margin:6px 0; font-family:Consolas,Menlo,monospace;'
        f' color:#c9d7ff; background-color:#2b2b36;">{inner}</div>'
    )


def _prose_html(text: str) -> str:
    """正文：逐行识别标题/引用/列表，其余走行内规则，行间用 <br> 保持分段。

    传进来的必须是**未转义**原文：`>` 是引用标记，转义成 `&gt;` 之后就认不
    出来了。转义在每一行内部做。
    """
    out: list[str] = []
    for line in text.split("\n"):
        if not line.strip():
            out.append("<br>")
            continue
        heading = _HEADING_LINE_RE.match(line)
        if heading:
            level = len(heading.group(2))
            size = "15.5px" if level <= 2 else "14px"
            out.append(
                f'<span style="font-size:{size}; font-weight:600;'
                f' color:#dfe4ff">{_inline_line(heading.group(3))}</span>'
            )
            continue
        quote = _QUOTE_LINE_RE.match(line)
        if quote:
            out.append(
                '<span style="color:#aeb4c8">▎'
                f"{_inline_line(quote.group(1))}</span>"
            )
            continue
        bullet = _BULLET_LINE_RE.match(line)
        if bullet:
            indent = "&nbsp;" * len(bullet.group(1).expandtabs(2))
            out.append(f"{indent}• {_inline_line(bullet.group(2))}")
            continue
        out.append(_inline_line(line))
    return "<br>".join(out)


def markdown_to_html(text: str) -> str:
    """把模型回复渲染成**受控** HTML：先转义，再套自己认识的少量标签。

    只在回复完成时调一次。流式过程中仍走纯文本（见 _Bubble.setText），因为
    每 45ms 重排一篇完整 HTML 比纯文本贵得多，长回复会把主线程占满。
    """
    source = str(text or "")
    if not source:
        return ""
    parts = _CODE_BLOCK_RE.split(source)
    blocks: list[str] = []
    for part in parts:
        if part.startswith("```"):
            inner = part[3:].rsplit("```", 1)[0]
            # 去掉 ```python 这类语言标注行，代码本身一字不动
            if "\n" in inner:
                _lang, _sep, inner = inner.partition("\n")
            blocks.append(_code_block_html(inner.rstrip("\n")))
        else:
            part = part.strip("\n")
            rendered = _prose_html(part) if part else ""
            if rendered:
                blocks.append(rendered)
    return "<br>".join(blocks)
