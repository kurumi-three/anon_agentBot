"""Turn-scoped inline HTML/SVG widget presentation tool for workbench chats."""
from __future__ import annotations

import re
from typing import Callable

from .capabilities import ToolCapabilities
from .types import ToolResult, ToolSpec

SHOW_WIDGET_TOOL = "show_widget"
TITLE_MAX_LENGTH = 80
HTML_MAX_LENGTH = 48_000

_EXTERNAL_RESOURCE_RE = re.compile(
    r"""<(?:script\b[^>]*\bsrc|link\b[^>]*\bhref)\s*=\s*['"]?https?:""",
    re.IGNORECASE,
)


def show_widget_spec(publish_widget: Callable[[str, str], dict | None]) -> ToolSpec:
    def argument_error(args: dict) -> str:
        if set(args) != {"title", "html"}:
            return "必须且只能提供 title 与 html 两个文本参数。"
        title = args.get("title")
        html = args.get("html")
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= TITLE_MAX_LENGTH:
            return f"title 必须在 1 到 {TITLE_MAX_LENGTH} 字符之间。"
        if not isinstance(html, str) or not 1 <= len(html.strip()) <= HTML_MAX_LENGTH:
            return f"html 必须在 1 到 {HTML_MAX_LENGTH} 字符之间。"
        trimmed = html.strip()
        if "<" not in trimmed or ">" not in trimmed:
            return "html 必须包含有效的 HTML 或 SVG 标签。"
        if _EXTERNAL_RESOURCE_RE.search(trimmed):
            return "html 必须完全自包含，不能引用外部 CDN 脚本或样式表；请改用内联 <style>、SVG 与原生脚本。"
        return ""

    def handle(args: dict) -> ToolResult:
        title = args["title"].strip()
        html = args["html"].strip()
        recorded = publish_widget(title, html)
        if recorded is None:
            return ToolResult(False, "", "当前会话不支持渲染可视化卡片。")
        return ToolResult(
            True,
            f"已在回复下方渲染可视化卡片「{title}」。正文只需给出精炼要点结论，不必重复罗列卡片中已呈现的完整明细数据。",
        )

    return ToolSpec(
        name=SHOW_WIDGET_TOOL,
        display_name="生成可视化卡片",
        description=(
            "在聊天回复下方嵌入一张自包含的 HTML/SVG 可视化卡片（沙箱隔离，不支持联网加载外部 CDN）。"
            "适合展示天气实况与预报、数据图表、指标对比、日程时间轴或交互小工具。"
            "建议直接使用沙箱预置的明暗自适应 CSS 变量：var(--w-bg)、var(--w-surface)、"
            "var(--w-text)、var(--w-muted)、var(--w-border)、var(--w-accent)、var(--w-accent-soft)。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "description": "卡片标题（简短中文，如「成都天气_11月24日」或「本周收支概览」）",
                },
                "html": {
                    "type": "string",
                    "description": "自包含的 HTML 片段或 SVG（可含内联 <style> 与原生 <script>，禁止引用外部 URL 资源）",
                },
            },
            "required": ["title", "html"],
            "additionalProperties": False,
        },
        handler=handle,
        argument_error=argument_error,
        capabilities=ToolCapabilities(),
        untrusted_output=False,
        remote_guest_allowed=False,
    )
