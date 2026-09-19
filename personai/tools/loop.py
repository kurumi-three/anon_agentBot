"""Multi-round tool calling loop (provider-agnostic)."""
from __future__ import annotations

import json
import re
import time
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
CheckpointFn = Callable[[], list[dict[str, Any]]]


class ToolEvidenceError(RuntimeError):
    """Do not retry/fall back after failing to journal an action."""

# 模型用**正文文本**模拟工具调用时的几种常见写法。真正的调用走
# OpenAI 的 tool_calls 结构化字段;这些标记出现在 content 里,只说明
# 这一跳的工具协议没生效(端点不支持 / 超时后退化成无工具请求),
# 模型却仍以为自己能调工具。原样渲染给用户就是一坨 XML 噪声。
_FAKE_TOOL_CALL_BLOCKS = (
    # DeepSeek DSML(全角竖线),成对或只有开头都要能剥
    re.compile(r"<[｜|]{1,2}DSML[｜|]{1,2}tool_calls>.*?(?:</[｜|]{1,2}DSML[｜|]{1,2}tool_calls>|$)", re.DOTALL),
    re.compile(r"<function_calls>.*?(?:</function_calls>|$)", re.DOTALL),
    re.compile(r"<tool_call>.*?(?:</tool_call>|$)", re.DOTALL),
    re.compile(r"<invoke\s+name=.*?(?:</invoke>|$)", re.DOTALL),
)


def strip_fake_tool_calls(text: str) -> tuple[str, bool]:
    """剥掉正文里被文本模拟的工具调用块。返回 (清理后文本, 是否剥过)。

    只删成块的标记结构,不碰行内提到的「tool_call」等字样。
    """
    value = str(text or "")
    cleaned = value
    for pattern in _FAKE_TOOL_CALL_BLOCKS:
        cleaned = pattern.sub("", cleaned)
    if cleaned == value:
        return value, False
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip(), True


def build_tools_hint(registry: ToolRegistry) -> str:
    """给 system 提示词的工具使用引导,按实际注册的工具动态生成。

    联网那句必须显式写:模型默认假设自己不能上网,只笼统说「可以调用
    工具」时,它要么声称无法联网,要么干等用户说「去网上查」。工具已经
    注册就意味着用户开了联网开关——授权模型自主决定何时查。
    """
    try:
        names = {spec.name for spec in registry.list_specs()}
    except Exception:  # noqa: BLE001
        names = set()
    lines = [
        "你可以使用只读工具了解屏幕、代码改动、工作区文件与本地知识。"
        "需要事实时先调用工具，不要编造看不到的内容。"
    ]
    if "web_search" in names:
        lines.append(
            "你能联网：web_search 搜索、web_fetch 读网页正文。凡是时效性内容"
            "（新闻、价格、天气、版本号、赛程）、超出你知识范围的事、或需要"
            "核实的事实，直接主动去查——不要等用户说「联网查一下」，也绝不要"
            "说自己无法上网。引用查到的内容时给出来源链接；查不到就如实说。"
        )
    if "save_memory" in names:
        lines.append(
            "用户给出长期有效的信息——常用网站、称呼、回答风格偏好、生活习惯、"
            "重要日子——或明说「记住」时，立即调 save_memory 存进长期记忆，"
            "并简短确认已记住；这些内容之后会自动出现在你的上下文里，"
            "不需要用户再重复。想不起来以前是否说过某事，先 recall_memory 查。"
        )
    if "get_system_status" in names:
        lines.append(
            "日期时间看提示词里的 [当前时间]；电脑状态（CPU/内存/电量）"
            "调 get_system_status。"
        )
    return "\n".join(lines)


def messages_with_tools_hint(
    messages: list[dict[str, Any]], registry: ToolRegistry
) -> list[dict[str, Any]]:
    """返回追加了工具引导的消息副本(system 段追加;没有 system 则前插)。

    不就地修改:调用方的原始消息还要留给「无工具纯流式」兜底用——
    兜底时没有工具,system 里残留「你能联网」会诱导模型编造工具调用。
    """
    hint = build_tools_hint(registry)
    out = [dict(m) for m in messages]
    for msg in out:
        if msg.get("role") == "system":
            base = str(msg.get("content") or "")
            msg["content"] = f"{base}\n\n{hint}".strip()
            return out
    return [{"role": "system", "content": hint}, *out]


def run_tool_loop_with_fallback(
    messages: list[dict[str, Any]],
    *,
    registry: ToolRegistry,
    complete_fn: CompleteFn,
    stream_fn: Optional[StreamFn],
    plain_stream: Callable[[list[dict[str, Any]]], str],
    max_rounds: int,
    on_delta: Optional[Callable[[str], None]] = None,
    on_tool_event: Optional[OnToolEvent] = None,
    request_approval: Optional[RequestApprovalFn] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    log_tag: str = "tools.loop",
    on_checkpoint: Optional[CheckpointFn] = None,
    on_tool_evidence: Optional[OnToolEvent] = None,
) -> str:
    """工具环 + 统一兜底:chat_panel 与 chat_api runtime 共用的编排入口。

    此前两边各抄一份「try 工具环 → 失败退纯流式」,已经漂移过一次
    (工具引导只接了 chat_panel)。收敛到这里之后:
    - 工具引导(build_tools_hint)在环内消息上自动生效,两边一致;
    - 兜底用调用方的原始消息(不带引导),没有工具就不自称有;
    - 用户主动停止时不再发起兜底请求。
    """
    logger = get_logger(log_tag)
    # Keep newly accepted user input even if the tool endpoint rejects tools
    # and we fall back to plain chat. Never silently drop a durable instruction.
    plain_messages = list(messages)

    def checkpoint() -> list[dict[str, Any]]:
        incoming = on_checkpoint() if on_checkpoint else []
        plain_messages.extend(incoming)
        return incoming

    try:
        full = run_tool_loop(
            messages_with_tools_hint(messages, registry),
            registry=registry,
            complete_fn=complete_fn,
            stream_fn=stream_fn,
            max_rounds=max_rounds,
            on_delta=on_delta,
            on_tool_event=on_tool_event,
            request_approval=request_approval,
            should_stop=should_stop,
            on_checkpoint=checkpoint,
            on_tool_evidence=on_tool_evidence,
        )
    except ToolEvidenceError:
        raise
    except Exception as exc:  # noqa: BLE001 — 环硬失败不该带走整轮对话
        logger.warning("tool loop failed, fallback to plain stream: %s", exc)
        full = ""
    if full:
        return full
    if should_stop is not None and should_stop():
        return full
    checkpoint()
    if should_stop is not None and should_stop():
        return ""
    return plain_stream(plain_messages)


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


def _tool_attempt(call, registry, round_idx, deferred, checkpoint, stopped,
                  emit_tool, request_approval, on_tool_evidence):
    identity = {"executionId": f"tool-{uuid.uuid4().hex}", "callId": call.id,
                "name": call.name, "round": round_idx, "arguments": call.arguments}

    def evidence(status, **fields):
        if on_tool_evidence:
            try:
                on_tool_evidence({**identity, "status": status, **fields})
            except Exception as exc:
                # The handler must not run if its start record cannot be saved.
                raise ToolEvidenceError("Unable to persist tool execution evidence") from exc

    evidence("pending", executed=False)
    spec = registry.get(call.name)
    decision, response_content, interaction_id = "approve", "", ""
    if not deferred and spec is not None and spec.requires_confirmation:
        interaction = _confirmation_payload(call, spec, round_idx)
        interaction_id = str(interaction["interactionId"])
        evidence("waiting", executed=False)
        if request_approval is None:
            approval = {"decision": "reject", "content": "The runtime cannot request confirmation."}
        else:
            try:
                approval = request_approval(interaction)
            except Exception as exc:
                approval = {"decision": "reject", "content": f"Confirmation failed: {exc}"}
        if not isinstance(approval, dict):
            approval = {}
        decision = str(approval.get("decision") or "reject").strip().lower()
        if decision not in {"approve", "reject", "revise", "cancel"}:
            decision = "reject"
        response_content = str(approval.get("content") or "").strip()
        emit_tool({**interaction, "status": {
            "approve": "approved", "reject": "rejected", "revise": "revised", "cancel": "cancelled",
        }[decision], "decision": decision})
    deferred.extend(checkpoint())
    if stopped() or decision == "cancel":
        evidence("cancelled", executed=False, error="Cancelled before execution")
        return None
    duration, executed = None, False
    if deferred:
        status = "skipped"
        result = ToolResult(ok=False, content="", name=call.name, call_id=call.id,
                            error="Not executed: new user requirements arrived. Replan before using tools.")
    elif decision == "revise":
        status = "skipped"
        result = ToolResult(ok=False, content="", name=call.name, call_id=call.id,
                            error="User requested a revised action: " + (response_content or "request confirmation again"))
    elif decision == "reject":
        status = "rejected"
        result = ToolResult(ok=False, content="", name=call.name, call_id=call.id,
                            error="User rejected the tool call, nothing was executed: " +
                            (response_content or "not approved") +
                            " Do not claim it succeeded and do not retry unless the user asks again.")
    else:
        evidence("running", executed=None)
        if stopped():
            evidence("cancelled", executed=False, error="Cancelled before execution")
            return None
        emit_tool({"type": "tool_call", "status": "running", "name": call.name,
                   "callId": call.id, "round": round_idx})
        if stopped():
            evidence("cancelled", executed=False, error="Cancelled before execution")
            return None
        started = time.perf_counter()
        result = registry.execute(call)
        duration = int((time.perf_counter() - started) * 1000)
        executed = spec is not None
        status = "completed" if result.ok else "failed"
    evidence(status, executed=executed, durationMs=duration,
             resultSummary=result.content, error=result.error)
    emit_tool({"type": "tool_call", "status": "done" if result.ok else "error",
               "name": call.name, "callId": call.id, "interactionId": interaction_id,
               "ok": result.ok, "round": round_idx})
    return result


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
    on_checkpoint: Optional[CheckpointFn] = None,
    on_tool_evidence: Optional[OnToolEvent] = None,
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

    def checkpoint() -> list[dict[str, Any]]:
        return on_checkpoint() if on_checkpoint else []

    def emit_tool(event: dict[str, Any]) -> None:
        if on_tool_event:
            try:
                on_tool_event(event)
            except Exception:  # noqa: BLE001
                return

    for round_idx in range(max_rounds):
        working.extend(checkpoint())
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
            # 端点拒绝 tools / 超时。这里**不再**原地无工具重试:working 带着
            # 「你能联网」的工具引导,没工具却仍这么问,模型只会在正文里编造
            # 工具调用(见 _FAKE_TOOL_CALL_BLOCKS)。抛出去让外层
            # run_tool_loop_with_fallback 用不带引导的原始消息流式兜底——
            # 那时模型没被告知有工具,会老实说自己查不了。
            _log.warning("tool-aware complete failed: %s", exc)
            raise

        incoming = checkpoint()
        if stopped():
            return ""
        if incoming:
            working.extend(incoming)
            # The plan was computed before the new requirement. Ask again
            # before executing any of its tool calls.
            continue

        if not isinstance(result, ChatCompletionResult):
            # Legacy str return
            text = str(result or "")
            if on_delta and text:
                on_delta(text)
            return text

        if result.has_tool_calls and round_idx < max_rounds - 1:
            working.append(_assistant_tool_call_message(result))
            deferred: list[dict[str, Any]] = []
            for call in result.tool_calls:
                deferred.extend(checkpoint())
                if stopped():
                    return ""
                tool_result = _tool_attempt(
                    call, registry, round_idx, deferred, checkpoint, stopped,
                    emit_tool, request_approval, on_tool_evidence,
                )
                if tool_result is None:
                    return ""
                working.append(tool_result.as_tool_message())
            working.extend(deferred)
            continue

        # Final answer path
        final, stripped = strip_fake_tool_calls(result.content or "")
        final = final.strip()
        if stripped:
            # 模型在正文里演了工具调用:这一跳的工具协议没真正生效。
            # 正文还剩内容就用剩下的,整条都是标记则抛给外层无引导重来。
            _log.warning("模型用正文模拟工具调用,已剥离标记(剩余 %d 字)", len(final))
            if not final:
                raise RuntimeError(
                    "模型以文本模拟工具调用,未走 tool_calls 协议"
                )
        if final:
            if on_delta:
                on_delta(final)
            return final

        # Empty content after tools or no tools — try stream/plain once more
        break

    working.extend(checkpoint())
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

    working.extend(checkpoint())
    if stopped():
        return ""
    try:
        result = complete_fn(working, **ckw)
    except Exception:
        raise
    if isinstance(result, ChatCompletionResult):
        text = result.content or ""
    else:
        text = str(result or "")
    text, stripped = strip_fake_tool_calls(text)
    if stripped:
        _log.warning("兜底补全里仍有模拟工具调用,已剥离")
        if not text:
            raise RuntimeError("模型以文本模拟工具调用,未走 tool_calls 协议")
    if on_delta and text:
        on_delta(text)
    return text
