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

# Reserved for the model's answer, and a margin for estimation error. Both are
# fractions of the window, so a small model is not given a fixed 4,000-token
# reserve it cannot afford.
OUTPUT_RESERVE_FRACTION = 0.10
SAFETY_MARGIN_FRACTION = 0.05


@dataclass(frozen=True)
class BudgetReport:
    system_tokens: int
    history_tokens: int
    tools_tokens: int
    image_count: int
    context_window: Optional[int]

    @property
    def total_tokens(self) -> int:
        return self.system_tokens + self.history_tokens + self.tools_tokens

    @property
    def input_budget(self) -> Optional[int]:
        """Window minus the output reserve and the safety margin, or None when the window is unknown."""
        if not self.context_window:
            return None
        return int(self.context_window * (1 - OUTPUT_RESERVE_FRACTION - SAFETY_MARGIN_FRACTION))

    @property
    def over_budget(self) -> Optional[bool]:
        budget = self.input_budget
        return None if budget is None else self.total_tokens > budget

    def as_log_line(self) -> str:
        budget = self.input_budget
        verdict = "unknown-window" if budget is None else ("OVER" if self.over_budget else "ok")
        return (
            f"request-budget total~{self.total_tokens} system~{self.system_tokens} "
            f"history~{self.history_tokens} tools~{self.tools_tokens} "
            f"images={self.image_count}(not-counted) budget={budget if budget is not None else '-'} "
            f"verdict={verdict}"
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
            *, context_window: Optional[int] = None) -> BudgetReport:
    """Measure one outgoing request. Deterministic for the same inputs."""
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
    )
