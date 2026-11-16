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

# Matches DSH's compaction-basic default. The output reserve is the request's own
# max_tokens, not a fixed share of the window. The headroom is a fixed number of
# tokens kept free for tool results and the answer's surroundings.
DEFAULT_HEADROOM_TOKENS = 65_536


@dataclass(frozen=True)
class BudgetReport:
    system_tokens: int
    history_tokens: int
    tools_tokens: int
    image_count: int
    context_window: Optional[int]
    # The request's own output cap, reserved out of the window (DSH: the effective maxTokens).
    # Zero when the request declares none, and the report says so.
    output_reserve: int = 0
    headroom_tokens: int = DEFAULT_HEADROOM_TOKENS

    @property
    def total_tokens(self) -> int:
        return self.system_tokens + self.history_tokens + self.tools_tokens

    @property
    def input_budget(self) -> Optional[int]:
        """Window minus the output reserve minus headroom; None when the window is unknown.

        Not a guarantee: the counts are estimates and images are not counted.
        """
        if not self.context_window:
            return None
        return self.context_window - self.output_reserve - self.headroom_tokens

    @property
    def misconfigured(self) -> bool:
        """The window cannot hold the output reserve plus headroom (DSH: no pressure
        budget). A verdict would then call every request over budget, so none is given."""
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
            f"images={self.image_count}(not-counted) "
            f"reserve={self.output_reserve} headroom={self.headroom_tokens} "
            f"budget={budget if budget is not None else '-'} verdict={verdict}"
        )


def _message_text_tokens(message: Mapping[str, Any]) -> tuple[int, int]:
    """(text tokens, image parts) for one chat message, including tool calls."""
    tokens, images = 0, 0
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
    for call in message.get("tool_calls") or []:
        if isinstance(call, Mapping) and isinstance(call.get("function"), Mapping):
            tokens += estimate_text_tokens(str(call["function"].get("arguments") or ""))
    return tokens, images


def measure(messages: list[dict[str, Any]], tools: Optional[list[dict[str, Any]]],
            *, context_window: Optional[int] = None, max_tokens: Optional[int] = None,
            headroom_tokens: int = DEFAULT_HEADROOM_TOKENS) -> BudgetReport:
    """Measure one outgoing request. Deterministic for the same inputs.

    ``max_tokens`` is the request's own output cap, reserved out of the window;
    ``None`` or 0 means the request declares none, so nothing is reserved.
    """
    system_tokens = history_tokens = images = 0
    for message in messages or []:
        if not isinstance(message, Mapping):
            continue
        tokens, image_parts = _message_text_tokens(message)
        images += image_parts
        if message.get("role") == "system":
            system_tokens += tokens
        else:
            history_tokens += tokens + 4  # per-message role overhead, as in usage_values
    tools_tokens = estimate_text_tokens(json.dumps(tools, ensure_ascii=False)) if tools else 0
    return BudgetReport(
        system_tokens=system_tokens,
        history_tokens=history_tokens,
        tools_tokens=tools_tokens,
        image_count=images,
        context_window=context_window,
        output_reserve=max(0, int(max_tokens or 0)),
        headroom_tokens=int(headroom_tokens),
    )
