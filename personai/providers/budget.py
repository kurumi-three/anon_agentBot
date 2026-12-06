"""Request budget, step 1 of the context-compression review: measure, never change.

The budget is measured on the request as it is actually sent: the system
prompt, the history, the tool definitions and the images. It is a
deterministic estimate, not an exact count. Images are counted as a number
only, because no token estimate for them exists here; the report says so.

Step 1 only observes. It returns a report and never alters the payload.
Enforcement (trimming, refusing) is a later step, decided from these reports.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from personai.metrics.usage_values import estimate_text_tokens
from personai.providers.provider_protocols import request_output_limit

MAX_HEADROOM_TOKENS = 65_536
IMAGE_TOKEN_ESTIMATE = 1024
_MIN_IMAGE_TOKENS = 256
_MAX_IMAGE_TOKENS = 1600


def estimate_image_tokens(width: Any = None, height: Any = None) -> int:
    """Conservative, deterministic token estimate for one raster image."""
    if isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0:
        tiles = ((width + 511) // 512) * ((height + 511) // 512)
        return max(_MIN_IMAGE_TOKENS, min(_MAX_IMAGE_TOKENS, tiles * 170 + 85))
    return IMAGE_TOKEN_ESTIMATE


@dataclass(frozen=True)
class BudgetReport:
    system_tokens: int
    history_tokens: int
    tools_tokens: int
    image_count: int
    context_window: Optional[int]
    output_reserve: int = 0
    headroom_tokens: int = 0
    image_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.system_tokens + self.history_tokens + self.tools_tokens

    @property
    def input_budget(self) -> Optional[int]:
        """Window minus the output reserve minus headroom; None when the window is unknown.

        Not a guarantee: text and image counts are deterministic estimates.
        """
        if not self.context_window:
            return None
        return self.context_window - self.output_reserve - self.headroom_tokens

    @property
    def misconfigured(self) -> bool:
        """There is no room for input after reserving room for output and tools."""
        budget = self.input_budget
        return budget is not None and budget <= 0

    @property
    def over_budget(self) -> Optional[bool]:
        budget = self.input_budget
        if budget is None or self.misconfigured:
            return None
        return self.total_tokens > budget

    def as_log_line(self) -> str:
        budget = self.input_budget
        if budget is None:
            verdict = "unknown-window"
        elif self.misconfigured:
            verdict = "window-too-small-for-reserve-and-headroom"
        else:
            verdict = "OVER" if self.over_budget else "ok"
        return (
            f"request-budget total~{self.total_tokens} system~{self.system_tokens} "
            f"history~{self.history_tokens} tools~{self.tools_tokens} "
            f"images={self.image_count}(~{self.image_tokens}tok) "
            f"reserve={self.output_reserve} headroom={self.headroom_tokens} "
            f"budget={budget if budget is not None else '-'} verdict={verdict}"
        )


def _message_text_tokens(message: Mapping[str, Any]) -> tuple[int, int, int]:
    """(text tokens, image parts, estimated image tokens) for one chat message."""
    tokens, images, image_tokens = 0, 0, 0
    content = message.get("content")
    if isinstance(content, str):
        tokens += estimate_text_tokens(content)
    elif isinstance(content, list):
        for part in content:
            if not isinstance(part, Mapping):
                continue
            if isinstance(part.get("text"), str):
                tokens += estimate_text_tokens(part["text"])
            if part.get("type") in ("image_url", "image", "input_image"):
                images += 1
                image_tokens += IMAGE_TOKEN_ESTIMATE
    if images == 0 and isinstance(message.get("_attachments"), list):
        for ref in message["_attachments"]:
            if not isinstance(ref, Mapping):
                continue
            images += 1
            image_tokens += estimate_image_tokens(ref.get("width"), ref.get("height"))
    for call in message.get("tool_calls") or []:
        if isinstance(call, Mapping) and isinstance(call.get("function"), Mapping):
            tokens += estimate_text_tokens(str(call["function"].get("arguments") or ""))
    return tokens, images, image_tokens


def measure(messages: list[dict[str, Any]], tools: Optional[list[dict[str, Any]]],
            *, context_window: Optional[int] = None, max_tokens: Optional[int] = None,
            protocol: str = "openai", headroom_tokens: Optional[int] = None) -> BudgetReport:
    """Estimate input and leave the same room for output and tools as compaction.

    When the request has no output cap, reserve up to 4,096 tokens for planning
    without adding a cap to the payload. With no known window, give no verdict.
    """
    window = context_window or 0
    output_limit = request_output_limit(protocol, max_tokens)
    output_reserve = min(4096, window // 8) if output_limit is None else output_limit
    headroom = min(MAX_HEADROOM_TOKENS, window // 10) if headroom_tokens is None else headroom_tokens
    system_tokens = history_tokens = images = total_image_tokens = 0
    for message in messages or []:
        if not isinstance(message, Mapping):
            continue
        tokens, image_parts, img_tokens = _message_text_tokens(message)
        images += image_parts
        total_image_tokens += img_tokens
        if message.get("role") == "system":
            system_tokens += tokens
        else:
            history_tokens += tokens + img_tokens + 4  # per-message role overhead, as in usage_values
    tools_tokens = estimate_text_tokens(json.dumps(tools, ensure_ascii=False)) if tools else 0
    return BudgetReport(
        system_tokens=system_tokens,
        history_tokens=history_tokens,
        tools_tokens=tools_tokens,
        image_count=images,
        context_window=context_window,
        output_reserve=output_reserve,
        headroom_tokens=headroom,
        image_tokens=total_image_tokens,
    )
