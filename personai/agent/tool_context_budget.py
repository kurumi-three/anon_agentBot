"""Fit desktop tool follow-ups without changing the conversation archive."""
from __future__ import annotations

from personai.agent import command_output
from personai.common.log import get_logger
from personai.providers.budget import measure
from personai.tools.loop import ToolBudgetReached

_log = get_logger("agent.tool_context_budget")
_RECOVERY = "_tool_recovery"


def fit(messages, tools, config, max_tokens, session_id, shortened):
    """Reuse projections already sent this turn; shorten only under pressure."""
    if not any(m.get("role") == "tool" or m.get(_RECOVERY) for m in messages):
        return messages
    # Keep host metadata local, including when testing or using other adapters.
    projected = []
    candidates = []
    for message in messages:
        ref = message.get(command_output.REF_KEY)
        if ref or message.get(_RECOVERY):
            message = {k: v for k, v in message.items() if k not in (command_output.REF_KEY, _RECOVERY)}
        if ref in shortened:
            message["content"] = shortened[ref]
        elif ref:
            candidates.append((len(str(message.get("content") or "")), len(projected), ref))
        projected.append(message)
    window = getattr(config, "context_window", None)
    if not window:
        return projected

    def estimate():
        return measure(projected, tools, context_window=window, max_tokens=max_tokens,
                       protocol=getattr(config, "protocol", "openai"))

    report = estimate()
    if report.over_budget is False:
        return projected
    if report.over_budget:
        before = report.total_tokens
        count = 0
        for _, index, ref in sorted(candidates, key=lambda item: (-item[0], item[1])):
            output = command_output.read(session_id, ref)
            if not output:
                continue
            preview = command_output.excerpt(
                output, ref, tool_name=str(projected[index].get("name") or command_output.COMMAND),
            )
            if len(preview) >= len(projected[index]["content"]):
                continue
            shortened[ref] = preview
            projected[index]["content"] = preview
            count += 1
            report = estimate()
            if report.over_budget is False:
                break
        if count:
            _log.info("tool-context-budget shortened=%d estimated=%d->%d budget=%d",
                      count, before, report.total_tokens, report.input_budget)
        if report.over_budget is False:
            return projected
    _log.info("tool-context-budget paused estimated=%d budget=%d", report.total_tokens, report.input_budget)
    raise ToolBudgetReached(0, projected, context_limit=True)
