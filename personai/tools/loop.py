"""Multi-round tool calling loop (provider-agnostic)."""
from __future__ import annotations

from personai.providers.provider_transport import RequestCancelled, RequestDeadlineExceeded

import json
import re
import time
import uuid
from typing import Any, Callable, Optional

from personai.common.log import get_logger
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


class ToolLoopError(RuntimeError):
    """A model request failed before finalization; retain all accepted context."""

    def __init__(self, message: str, messages: list[dict[str, Any]]) -> None:
        super().__init__(message)
        self.messages = [dict(item) for item in messages]


class ToolReplyError(RuntimeError):
    """An invalid final reply must not be published or trigger another retry."""


_FINAL_ANSWER_MARKER = "[PersonAI 本轮工具收尾]"
_FINAL_ANSWER_RULES = (
    "本次请求不提供工具，只能根据已有对话和真实工具结果给出最终答复。"
    "遵守最新的用户要求（包括年份、地区、范围等），不要继续请求工具，"
    "不要输出 DSML、XML 工具指令或假装执行操作。"
    "区分已查到的资料、已核实的事实和仍未完成的部分；引用已有的来源链接。"
    "搜索摘要不等于已阅读网页或核实官方大纲，旧年份资料不等于最新年份结论。"
    "没有成功写入文件的工具结果，不得声称已经下载、保存或交付文件。"
    "工具不足、失败、被拒绝或未完成时如实说明，不编造结果或承诺后台继续执行。"
)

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
_FAKE_TOOL_CALL_MARKER = re.compile(
    r"</?[｜|]{1,2}DSML(?:[｜|]|$)|<(?:function_calls|tool_call)(?:\s|>|$)|<invoke\s+name\s*=",
    re.IGNORECASE,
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
        "根据本轮提供的工具描述和参数选择能力，不要假定未提供的工具存在。"
        "必填参数先从上下文获取，缺少且影响执行时询问用户，不得猜测操作对象或授权。"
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

    不就地修改；续问时先移除上轮的临时工具/收尾提示，再注入一次。
    """
    hint = build_tools_hint(registry)
    out = without_tool_loop_prompts(messages, registry)
    for msg in out:
        if msg.get("role") == "system":
            base = str(msg.get("content") or "")
            msg["content"] = f"{base}\n\n{hint}".strip()
            return out
    return [{"role": "system", "content": hint}, *out]


def _without_legacy_advice(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Discard transient advice from older in-memory conversation snapshots."""
    return [dict(message) for message in messages if not (
        message.get("role") == "system"
        and str(message.get("content") or "").startswith("[PersonAI 本轮能力建议]"))]


def without_tool_loop_prompts(
    messages: list[dict[str, Any]], registry: ToolRegistry
) -> list[dict[str, Any]]:
    """Remove only our temporary system instructions, preserving persona/evidence."""
    hint = build_tools_hint(registry)

    out = []
    for original in _without_legacy_advice(messages):
        msg = dict(original)
        if msg.get("role") == "system":
            content = str(msg.get("content") or "")
            if content.startswith(_FINAL_ANSWER_MARKER):
                continue
            if content == hint:
                continue
            if content.endswith("\n\n" + hint):
                msg["content"] = content[:-(len(hint) + 2)]
        out.append(msg)
    return out


def _checked_reply(result: Any) -> str:
    if isinstance(result, ChatCompletionResult):
        if result.has_tool_calls:
            raise ToolReplyError("收尾时模型仍请求工具调用，未生成有效答复；这些请求没有被执行。")
        text = result.content or ""
    else:
        text = str(result or "")
    has_marker = bool(_FAKE_TOOL_CALL_MARKER.search(text))
    text, stripped = strip_fake_tool_calls(text)
    if stripped or has_marker:
        # Even mixed prose can be only 'I will search'. Do not mark it completed.
        raise ToolReplyError(
            "模型把工具指令写进了正文，未生成有效答复；这些文本指令没有被执行。"
            "请检查当前模型或接口的工具调用兼容性。"
        )
    if not text.strip():
        raise ToolReplyError("模型没有返回有效答复。")
    return text.strip()


def _buffered_stream(
    stream_fn: StreamFn, messages: list[dict[str, Any]], *,
    should_stop: Optional[Callable[[], bool]] = None, **kwargs: Any,
) -> str:
    # Hold every delta, including split protocol tags, until validation succeeds.
    chunks: list[str] = []
    result = stream_fn(messages, on_delta=chunks.append, should_stop=should_stop, **kwargs)
    if should_stop and should_stop():
        return ""
    if chunks:
        _checked_reply("".join(chunks))
    return _checked_reply(result)


def _final_answer(
    messages: list[dict[str, Any]], *, registry: ToolRegistry,
    invoke: Callable[[list[dict[str, Any]]], Any], reason: str,
    on_delta: Optional[Callable[[str], None]],
    should_stop: Optional[Callable[[], bool]],
) -> str:
    if should_stop and should_stop():
        return ""
    final_messages = without_tool_loop_prompts(messages, registry)
    final_messages.append({"role": "system", "content":
                           _FINAL_ANSWER_MARKER + "\n" + reason + "\n" + _FINAL_ANSWER_RULES})
    result = invoke(final_messages)
    if should_stop and should_stop():
        return ""
    final = _checked_reply(result)
    if on_delta:
        on_delta(final)
    return final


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

    工具阶段失败时至多一次无工具收尾，保留已执行结果与追加要求。
    plain_stream 必须只返回完整文本，不直接向 UI 发 delta；统一校验后发布。
    收尾失败、证据写入失败与取消均不触发再次请求或工具重放。
    """
    logger = get_logger(log_tag)
    working = messages_with_tools_hint(_without_legacy_advice(messages), registry)
    try:
        return run_tool_loop(
            working,
            registry=registry,
            complete_fn=complete_fn,
            stream_fn=stream_fn,
            max_rounds=max_rounds,
            on_delta=on_delta,
            on_tool_event=on_tool_event,
            request_approval=request_approval,
            should_stop=should_stop,
            on_checkpoint=on_checkpoint,
            on_tool_evidence=on_tool_evidence,
        )
    except ToolLoopError as exc:
        if should_stop and should_stop():
            return ""
        logger.warning("工具阶段失败，保留结果后仅收尾一次：%s", exc)
        working = list(exc.messages)
        if on_checkpoint:
            working.extend(on_checkpoint())
        return _final_answer(
            working, registry=registry, invoke=plain_stream, reason=str(exc),
            on_delta=on_delta, should_stop=should_stop,
        )


def _assistant_tool_call_message(result: ChatCompletionResult) -> dict[str, Any]:
    """Build the assistant message that carries tool_calls for the next request."""
    if result.raw_message and result.raw_message.get("tool_calls"):
        # Prefer provider-shaped message when available.
        msg = {
            "role": "assistant",
            "content": result.content or None,
            "tool_calls": result.raw_message.get("tool_calls"),
        }
        for key in ("_responses_output", "_anthropic_content", "reasoning_content"):
            if key in result.raw_message:
                msg[key] = result.raw_message[key]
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
                if isinstance(exc, (RequestCancelled, RequestDeadlineExceeded)):
                    raise
                # The handler must not run if its start record cannot be saved.
                raise ToolEvidenceError("Unable to persist tool execution evidence") from exc

    evidence("pending", executed=False)
    spec = registry.get(call.name)
    validation = registry.validate_arguments(call) if spec is not None else None
    decision, response_content, interaction_id = "approve", "", ""
    if not deferred and validation is None and spec is not None and spec.requires_confirmation:
        interaction = _confirmation_payload(call, spec, round_idx)
        interaction_id = str(interaction["interactionId"])
        evidence("waiting", executed=False)
        if request_approval is None:
            approval = {"decision": "reject", "content": "The runtime cannot request confirmation."}
        else:
            try:
                approval = request_approval(interaction)
            except Exception as exc:
                if isinstance(exc, (RequestCancelled, RequestDeadlineExceeded)):
                    raise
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
    elif validation is not None:
        status, result = "skipped", validation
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
        result = registry.execute(call, should_stop=stopped)
        duration = int((time.perf_counter() - started) * 1000)
        executed = spec is not None
        status = "completed" if result.ok else "failed"
    evidence(status, executed=executed, durationMs=duration,
             resultSummary=result.content, error=result.error,
             artifacts=result.artifacts if result.ok and executed else [])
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
    - All max_rounds rounds may execute tools. If needed, finalize once without
      tools using stream_fn (buffered before UI output) or complete_fn.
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

    reason = "已达到本次工具请求轮数上限。"
    for round_idx in range(max_rounds):
        incoming = checkpoint()
        if incoming:
            working = _without_legacy_advice(working)
            working.extend(incoming)
        if stopped():
            return ""

        try:
            result = complete_fn(
                working,
                tools=schemas,
                tool_choice="auto",
                **ckw,
            )
        except ToolEvidenceError:
            raise
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, (RequestCancelled, RequestDeadlineExceeded)):
                raise
            _log.warning("tool-aware complete failed: %s", exc)
            raise ToolLoopError(
                "本轮工具模型请求失败，未执行该请求的新操作。", working,
            ) from exc

        incoming = checkpoint()
        if stopped():
            return ""
        if incoming:
            working = _without_legacy_advice(working)
            working.extend(incoming)
            # The plan was computed before the new requirement. Ask again
            # before executing any of its tool calls.
            continue

        if isinstance(result, ChatCompletionResult) and result.has_tool_calls:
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
            if deferred:
                working = _without_legacy_advice(working)
                working.extend(deferred)
            continue

        content = result.content if isinstance(result, ChatCompletionResult) else result
        if not str(content or "").strip():
            reason = "模型在工具阶段没有提供最终答复。"
            break
        try:
            final = _checked_reply(result)
        except ToolReplyError as exc:
            raise ToolLoopError(str(exc), working) from exc
        if on_delta:
            on_delta(final)
        return final

    working.extend(checkpoint())
    if stopped():
        return ""

    def invoke(final_messages):
        if stream_fn is not None:
            return _buffered_stream(stream_fn, final_messages, should_stop=should_stop, **skw)
        return complete_fn(final_messages, **ckw)

    return _final_answer(
        working, registry=registry, invoke=invoke, reason=reason,
        on_delta=on_delta, should_stop=should_stop,
    )
