"""Multi-round tool calling loop (provider-agnostic)."""
from __future__ import annotations

import json
import uuid
from typing import Any, Callable, Optional

from ..log import get_logger
from .registry import ToolRegistry
from .types import ChatCompletionResult, ToolCall, ToolResult

_log = get_logger("tools.loop")

CompleteFn = Callable[..., ChatCompletionResult]
StreamFn = Callable[..., str]
OnToolEvent = Callable[[dict[str, Any]], None]
RequestApprovalFn = Callable[[dict[str, Any]], dict[str, Any]]


def _assistant_tool_call_message(result: ChatCompletionResult) -> dict[str, Any]:
    """Build the assistant message that carries tool_calls for the next request."""
    if result.raw_message and result.raw_message.get("tool_calls"):
        # Prefer provider-shaped message when available.
        msg = {
            "role": "assistant",
            "content": result.content or None,
            "tool_calls": result.raw_message.get("tool_calls"),
        }
        return msg

    tool_calls = []
    for call in result.tool_calls:
        args_raw = call.arguments_raw
        if not args_raw:
            try:
                args_raw = json.dumps(call.arguments or {}, ensure_ascii=False)
            except (TypeError, ValueError):
                args_raw = "{}"
        tool_calls.append(
            {
                "id": call.id or f"call_{uuid.uuid4().hex[:12]}",
                "type": "function",
                "function": {
                    "name": call.name,
                    "arguments": args_raw,
                },
            }
        )
    return {
        "role": "assistant",
        "content": result.content or None,
        "tool_calls": tool_calls,
    }


def _confirmation_payload(call: ToolCall, spec: Any, round_idx: int) -> dict[str, Any]:
    return {
        "type": "confirmation",
        "status": "waiting",
        "interactionId": f"tool-confirm-{uuid.uuid4().hex}",
        "title": f"Allow Agent to run {call.name}?",
        "message": str(spec.description or "This action needs confirmation."),
        "risk": str(spec.risk or "medium"),
        "action": {
            "kind": "tool_call",
            "name": call.name,
            "arguments": dict(call.arguments or {}),
        },
        "callId": call.id,
        "round": round_idx,
    }


def run_tool_loop(
    messages: list[dict[str, Any]],
    *,
    registry: ToolRegistry,
    complete_fn: CompleteFn,
    stream_fn: Optional[StreamFn] = None,
    max_rounds: int = 4,
    on_delta: Optional[Callable[[str], None]] = None,
    on_tool_event: Optional[OnToolEvent] = None,
    request_approval: Optional[RequestApprovalFn] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    complete_kwargs: Optional[dict[str, Any]] = None,
    stream_kwargs: Optional[dict[str, Any]] = None,
) -> str:
    """Run tool rounds then return final assistant text.

    - Tool rounds use non-stream `complete_fn` (must accept tools=...).
    - Final answer uses `stream_fn` when provided (for UI streaming); otherwise
      another complete_fn call without forcing tools.
    - Mutates a shallow copy of messages; caller keeps original list intact.
    """
    if max_rounds < 1:
        max_rounds = 1
    working: list[dict[str, Any]] = list(messages)
    schemas = registry.openai_tools()
    ckw = dict(complete_kwargs or {})
    skw = dict(stream_kwargs or {})

    def stopped() -> bool:
        return bool(should_stop and should_stop())

    def emit_tool(event: dict[str, Any]) -> None:
        if on_tool_event:
            try:
                on_tool_event(event)
            except Exception:  # noqa: BLE001
                return

    for round_idx in range(max_rounds):
        if stopped():
            return ""

        try:
            result = complete_fn(
                working,
                tools=schemas,
                tool_choice="auto",
                **ckw,
            )
        except TypeError:
            # complete_fn may not accept tools yet — degrade to plain completion
            result = complete_fn(working, **ckw)
        except Exception as exc:  # noqa: BLE001
            # Provider rejected tools: fall back once without tools
            _log.warning("tool-aware complete failed, fallback without tools: %s", exc)
            try:
                result = complete_fn(working, **ckw)
            except Exception:
                raise

        if not isinstance(result, ChatCompletionResult):
            # Legacy str return
            text = str(result or "")
            if on_delta and text:
                on_delta(text)
            return text

        if result.has_tool_calls and round_idx < max_rounds - 1:
            working.append(_assistant_tool_call_message(result))
            for call in result.tool_calls:
                if stopped():
                    return ""
                emit_tool(
                    {
                        "type": "tool_call",
                        "status": "running",
                        "name": call.name,
                        "callId": call.id,
                        "round": round_idx,
                    }
                )
                spec = registry.get(call.name)
                decision = "approve"
                response_content = ""
                interaction_id = ""
                if spec is not None and spec.requires_confirmation:
                    interaction = _confirmation_payload(call, spec, round_idx)
                    interaction_id = str(interaction["interactionId"])
                    if request_approval is None:
                        approval = {
                            "decision": "reject",
                            "content": "The runtime cannot request confirmation.",
                        }
                    else:
                        try:
                            approval = request_approval(interaction)
                        except Exception as exc:  # noqa: BLE001
                            approval = {
                                "decision": "reject",
                                "content": f"Confirmation failed: {exc}",
                            }
                    if not isinstance(approval, dict):
                        approval = {}
                    decision = str(approval.get("decision") or "reject").strip().lower()
                    if decision not in {"approve", "reject", "revise", "cancel"}:
                        decision = "reject"
                    response_content = str(approval.get("content") or "").strip()
                    emit_tool(
                        {
                            **interaction,
                            "status": {
                                "approve": "approved",
                                "reject": "rejected",
                                "revise": "revised",
                                "cancel": "cancelled",
                            }[decision],
                            "decision": decision,
                        }
                    )

                if decision == "approve":
                    tool_result = registry.execute(call)
                elif decision == "revise":
                    tool_result = ToolResult(
                        ok=False,
                        content="",
                        error="User requested a revised action: " + (
                            response_content or "request confirmation again"
                        ),
                        name=call.name,
                        call_id=call.id,
                    )
                elif decision == "cancel":
                    return ""
                else:
                    tool_result = ToolResult(
                        ok=False,
                        content="",
                        error="User rejected the tool call: " + (
                            response_content or "not approved"
                        ),
                        name=call.name,
                        call_id=call.id,
                    )
                emit_tool(
                    {
                        "type": "tool_call",
                        "status": "done" if tool_result.ok else "error",
                        "name": call.name,
                        "callId": call.id,
                        "interactionId": interaction_id,
                        "ok": tool_result.ok,
                        "round": round_idx,
                    }
                )
                working.append(tool_result.as_tool_message())
            continue

        # Final answer path
        final = (result.content or "").strip()
        if final:
            if on_delta:
                on_delta(final)
            return final

        # Empty content after tools or no tools — try stream/plain once more
        break

    if stopped():
        return ""

    # Stream final without tools for better UX
    if stream_fn is not None:
        try:
            return stream_fn(
                working,
                on_delta=on_delta,
                should_stop=should_stop,
                **skw,
            )
        except Exception as exc:  # noqa: BLE001
            _log.warning("final stream failed, plain complete: %s", exc)

    try:
        result = complete_fn(working, **ckw)
    except Exception:
        raise
    if isinstance(result, ChatCompletionResult):
        text = result.content or ""
    else:
        text = str(result or "")
    if on_delta and text:
        on_delta(text)
    return text
