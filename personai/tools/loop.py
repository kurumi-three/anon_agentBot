"""Multi-round tool calling loop (provider-agnostic)."""
from __future__ import annotations
from .approval import bind_environment


from personai.providers.provider_protocols import ProviderHTTPError
from personai.providers.provider_transport import RequestCancelled, RequestDeadlineExceeded
from personai.platform_adapter import network

import json
from copy import deepcopy
import re
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import ContextVar, copy_context
from typing import Any, Callable, Optional

from personai.common.log import get_logger
from .ask_user import ASK_USER_TOOL, QuestionTimedOut
from .hooks import BeforeToolCallHooks, run_before_tool_call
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


class ToolBudgetReached(RuntimeError):
    """A resumable boundary, not a failed model request."""
    def __init__(self, rounds: int, messages: list[dict[str, Any]], *, context_limit: bool = False) -> None:
        text = ("tool_context_limit: 下一次模型请求超过上下文预算，工具执行记录已保存，可继续处理。"
                if context_limit else f"tool_round_limit: 本轮已完成 {rounds} 轮工具请求，进度已保存，可继续执行剩余部分。")
        super().__init__(text)
        self.messages = [dict(message) for message in messages]


class ToolReplyError(RuntimeError):
    """An invalid final reply must not be published or trigger another retry."""


class _PendingToolAttempt:
    """Only the handler runs in a worker; evidence and output stay on the caller."""

    def __init__(self, future: Future, finish: Callable) -> None:
        self.future = future
        self.finish = finish

    def resolve(self) -> ToolResult:
        result, duration, tainted = self.future.result()
        if tainted:
            from personai.security.injection import mark_tainted
            mark_tainted()
        return self.finish(result, duration, result.handler_executed,
                           "completed" if result.ok else "failed")


_FINAL_ANSWER_MARKER = "[PersonAI 本轮工具收尾]"
_FINAL_ANSWER_RULES = (
    "本次请求不提供工具，只能根据已有对话和真实工具结果给出最终答复。"
    "第一段必须先用一两句话把已经查到的关键结论汇总给用户（读到了什么、"
    "得出了什么），再展开细节或说明仍未完成的部分；不要只罗列做过哪些工具调用，"
    "也不要把「轮数用尽」本身当成答复。"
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


def _deferred_catalogue_line(specs) -> str:
    """0015: name and one-line summary of each deferred tool, for the system prompt.

    It depends only on the registered tools, never on what is activated, so it
    is byte-stable across the rounds of one session. Empty when nothing is deferred.
    """
    from .activation import ACTIVATE_TOOL
    # getattr: callers may pass lightweight stand-ins that predate the field.
    deferred = sorted((spec for spec in specs if getattr(spec, "deferred", False)), key=lambda spec: spec.name)
    if not deferred:
        return ""
    entries = "\n".join(f"- {spec.summary_line()}" for spec in deferred)
    return (
        "以下工具本轮只列出名字和简介，没有完整定义。需要时调用 "
        f"{ACTIVATE_TOOL}（参数 name 为工具名）激活，下一轮起才能直接调用它；"
        "不要凭名字猜参数。\n工具目录：\n" + entries
    )


def build_tools_hint(registry: ToolRegistry) -> str:
    """给 system 提示词的工具使用引导,按实际注册的工具动态生成。

    联网那句必须显式写:模型默认假设自己不能上网,只笼统说「可以调用
    工具」时,它要么声称无法联网,要么干等用户说「去网上查」。工具已经
    注册就意味着用户开了联网开关——授权模型自主决定何时查。
    """
    try:
        specs = registry.list_specs()
        names = {spec.name for spec in specs}
    except Exception:  # noqa: BLE001
        names, specs = set(), []
    from .file_sandbox import availability
    from .capabilities import file_tool
    has_file_tools = any(file_tool(spec) for spec in specs)
    files_ok, files_reason = True, ''
    if has_file_tools:
        files_ok, files_reason, _ = availability()
    if has_file_tools and not files_ok:
        # 工具还注册着，但每次调用都会被拒绝：必须现在说清楚。否则模型会
        # 一边看到「你能读工作区文件」、一边被拦，然后编一个「路径在工作区
        # 之外、要我发起访问请求吗」的假理由，把权限问题说成路径问题。
        opening = (
            "你可以使用只读工具了解屏幕与代码改动，但本轮没有任何可用的文件工具"
            "（读文件、列目录、保存文档都不可用）。"
            "需要事实时先调用可用工具，不要编造看不到的内容。"
        )
    elif has_file_tools:
        opening = (
            "你可以使用只读工具了解屏幕、代码改动、工作区文件与本地知识。"
            "需要事实时先调用工具，不要编造看不到的内容。"
        )
    else:
        opening = (
            "你可以使用本轮提供的只读工具获取信息。"
            "需要事实时先调用工具，不要编造看不到的内容。"
        )
    catalogue = _deferred_catalogue_line(specs)
    lines = [
        opening,
        "根据本轮提供的工具描述和参数选择能力，不要假定未提供的工具存在。",
        *([catalogue] if catalogue else []),
        # 每多一轮工具循环就多一整次模型调用（数秒）；模型默认像翻抽屉一样
        # 一次看一个地方，看完再想下一步。开局想清楚要看什么、并行发出去，
        # 是同一信息量下最少的轮数。
        "调用工具前先想清楚本轮要确认什么，把需要的信息一次凑齐：多个独立的"
        "读取（列目录、读文件、检索）可以在同一轮并行发出，不要一步一问、"
        "看完一个结果再想下一个。上一轮已经返回的目录内容和文件片段仍在"
        "上下文里，不要重复请求同一目录或同一文件；确信信息足够后直接作答。",
        "用户已明确要求操作且对象、内容明确时，直接调用支持该操作的工具；"
        "不要先在正文问「你点头我就做」「确认后我再试」或要求用户再次批准同一任务。"
        "运行时会检查权限并在需要时发起正式审批，调用工具不等于绕过审批。"
        "授权只允许已有工具执行，不会新增工具、解除工具本身的格式限制或自动更改工作区；"
        "缺少对应能力时说明具体缺口并给出可用的替代产出，不要许诺「开权限就能写」。",
        "必填参数先从上下文获取，缺少且影响执行时询问用户，不得猜测操作对象或授权。",
    ]
    if has_file_tools and not files_ok:
        lines.append(
            "本轮文件工具不可用：" + files_reason + "。"
            "不要声称能读取任何文件，也不要编造「路径在工作区之外」「需要授权」"
            "「要我发起一次访问请求」这类理由——本轮没有可用的授权流程。"
            "直接告诉用户当前会话没有固定工作区，需要在新建会话时选择工作区，"
            "然后继续回答其余问题。"
        )
    if 'edit_file' in names or 'write_file' in names:
        lines.append(
            '你可以直接改这个项目的文件：edit_file 按原文替换一处（局部修改优先用它），'
            'write_file 新建文件或整体覆盖。改已有文件前必须先用 read_file 读过它，'
            '读过之后被别人改过也要重读；old_string 要逐字照抄 read_file 显示的原文（不含行号）。'
            '用户要求实现或修改功能时直接改。项目里已经有测试的，同时补上或改好对应的测试，'
            '沿用项目现有的测试框架和写法；项目没有测试就不要自己搭测试框架。'
            '改完简要说明改了哪些文件、补了哪些测试；没有运行过的测试写明“未运行”。'
        )
    if 'run_command' in names:
        lines.append(
            '改完代码后用 run_command 在沙箱里运行项目的测试或检查命令，看结果再回答；不用先问用户。'
            '沙箱拦下的操作（git commit、改项目外的文件等）不要绕路重试，告诉用户或改用 run_shell。'
        )
    elif 'save_document' in names:
        lines.append(
            'save_document 仅能在会话工作区 deliverables/ 新建 .md/.txt，不能编辑现有文件、'
            '写其他目录或修改 .py 等源码。若本轮没有另一个明确支持编辑的工具，'
            '就不能承诺直接修改项目；可给出具体代码改动供用户应用。'
        )
    if "send_emoji" in names:
        lines.append(
            "本轮还可用 send_emoji 向当前 QQ 会话发送受管表情；仅在合适的轻松互动或用户要求时使用。"
            "每轮最多一张；没有匹配素材或发送受限时直接用文字，不反复调用。工具成功只表示登记待发。"
        )
    if "web_search" in names:
        web_capability = ("web_search 搜索、web_fetch 读网页正文。" if "web_fetch" in names else
                          "web_search 提供公开网页的标题、链接和摘要；本轮不能读取网页全文。")
        lines.append(
            "你能联网：" + web_capability + "凡是时效性内容"
            "（新闻、价格、天气、版本号、赛程）、超出你知识范围的事、或需要"
            "核实的事实，直接主动去查——不要等用户说「联网查一下」，也绝不要"
            "无依据地声称自己无法上网；如果本轮权限快照禁止联网，必须遵守并说明限制。引用查到的内容时给出来源链接；查不到就如实说。"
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
            content = content.split("\n\n" + _FINAL_ANSWER_MARKER, 1)[0]
            msg["content"] = content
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


class _ReplyPreview:
    """Show model prose while holding markup for the final tool-protocol check."""

    def __init__(self, emit, reset) -> None:
        self._emit = emit
        self._reset = reset
        self._shown = 0
        self._whitespace = ""
        self._hold_markup = False

    def feed(self, chunk: str) -> None:
        if not self._emit or not self._reset or self._hold_markup:
            return
        text = self._whitespace + chunk
        if not self._shown:
            text = text.lstrip()
        # Every fake-tool marker starts with '<', including markers split
        # across frames. The final reply check owns this suffix.
        prefix, marker, _ = text.partition("<")
        self._hold_markup = bool(marker)
        ready = prefix.rstrip()
        self._whitespace = prefix[len(ready):]
        if ready:
            self._shown += len(ready)
            self._emit(ready)

    def clear(self) -> None:
        if self._shown:
            self._reset()
            self._shown = 0

    def finish(self, reply: str) -> None:
        if self._emit and len(reply) > self._shown:
            self._emit(reply[self._shown:])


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
    instruction = _FINAL_ANSWER_MARKER + "\n" + reason + "\n" + _FINAL_ANSWER_RULES
    # Strict chat gateways allow system instructions only before conversation turns.
    # Keep one leading system message and leave user/tool evidence in its original role.
    if final_messages and final_messages[0].get("role") == "system":
        final_messages[0]["content"] = str(final_messages[0].get("content") or "") + "\n\n" + instruction
    else:
        final_messages.insert(0, {"role": "system", "content": instruction})
    result = invoke(final_messages)
    if should_stop and should_stop():
        return ""
    final = _checked_reply(result)
    if on_delta:
        on_delta(final)
    return final


@bind_environment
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
    pause_on_budget: bool = False,
    parallel_searches: bool = False,
    approval_available: Optional[bool] = None,
    tool_hooks: BeforeToolCallHooks | None = None,
    model_location: str = "unknown",
    stream_result_fn: Optional[CompleteFn] = None,
    on_response_reset: Optional[Callable[[], None]] = None,
) -> str:
    """工具环 + 统一兜底:chat_panel 与 chat_api runtime 共用的编排入口。

    工具协议失败时至多一次无工具收尾，保留已执行结果与追加要求。
    网络/超时、鉴权、限流和服务端 HTTP 故障直接上报，不另发同线路兜底。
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
            pause_on_budget=pause_on_budget,
            parallel_searches=parallel_searches,
            approval_available=approval_available,
            tool_hooks=tool_hooks,
            model_location=model_location,
            stream_result_fn=stream_result_fn,
            on_response_reset=on_response_reset,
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


_model_location: ContextVar[str] = ContextVar("tool_loop_model_location", default="unknown")


def _confirmation_notes(spec: Any, registry: Optional[ToolRegistry] = None) -> list[str]:
    from personai.security.injection import confirmation_notes
    untrusted = (registry.output_untrusted(spec.name) if registry is not None
                 else bool(getattr(spec, "untrusted_output", False)))
    return confirmation_notes(untrusted_output=bool(untrusted), model_location=_model_location.get())


def _with_notes(interaction: dict[str, Any], notes: list[str]) -> dict[str, Any]:
    """Attach the notes as a list (for UIs that lay them out) and as text appended
    to the message (for UIs that only show the message)."""
    if notes:
        interaction["notes"] = list(notes)
        interaction["message"] = (str(interaction.get("message") or "").rstrip() + "\n\n" + "\n".join(notes)).strip()
    return interaction


def _confirmation_payload(call: ToolCall, spec: Any, round_idx: int) -> dict[str, Any]:
    message = str(spec.description or "This action needs confirmation.")
    # 确认弹窗只显示 message；需要用户看清具体授权对象（如目录路径）时，
    # 工具可以按本次参数生成正文。生成失败不影响确认流程，退回静态描述。
    # 生成的正文另存一份在 detail：message 之后会追加来源/去向说明，
    # detail 保持工具原文，供只显示一句问话的界面（桌宠气泡）原样附上。
    detail = ""
    resolver = getattr(spec, "confirmation_message", None)
    if callable(resolver):
        try:
            dynamic = resolver(dict(call.arguments or {}))
            if isinstance(dynamic, str) and dynamic.strip():
                message = detail = dynamic.strip()
        except Exception:  # noqa: BLE001
            pass
    label = str(getattr(spec, "display_name", "") or "").strip()
    return {
        "type": "confirmation",
        "status": "waiting",
        "interactionId": f"tool-confirm-{uuid.uuid4().hex}",
        "title": f"允许执行{label}？" if label else f"Allow Agent to run {call.name}?",
        "message": message,
        **({"detail": detail} if detail else {}),
        "risk": str(spec.risk or "medium"),
        "action": {
            "kind": "tool_call",
            "name": call.name,
            "arguments": deepcopy(call.arguments or {}),
            **({"label": label} if label else {}),
        },
        "callId": call.id,
        "round": round_idx,
        # 强确认：语音时要跟念随机数字。工具自己声明的，或本轮读到过注入内容。
        "strongConfirm": bool(getattr(spec, "strong_confirmation", False)),
    }


def _tool_attempt(call, registry, round_idx, deferred, checkpoint, stopped,
                  emit_tool, request_approval, on_tool_evidence, *, executor=None, skip_reason="", hooks=()):
    from .file_sandbox import RESERVED, prepare_escalation, one_call, failure, current_policy
    from .approval import request as request_file_approval, ApprovalTarget
    identity = {"executionId": f"tool-{uuid.uuid4().hex}", "callId": call.id,
                "name": call.name, "round": round_idx, "arguments": call.arguments}

    def evidence(status, **fields):
        if on_tool_evidence:
            try:
                return on_tool_evidence({**identity, "status": status, **fields})
            except Exception as exc:
                if isinstance(exc, (RequestCancelled, RequestDeadlineExceeded)):
                    raise
                raise ToolEvidenceError("Unable to persist tool execution evidence") from exc
        return None

    def denied(result, status='rejected'):
        evidence(status, executed=False, error=result.error)
        emit_tool({'type': 'tool_call', 'status': 'error', 'name': call.name,
                   'callId': call.id, 'round': round_idx, 'ok': False})
        return result

    if skip_reason:
        evidence('pending', executed=False)
        return denied(failure(call, skip_reason, 'skipped'), 'skipped')
    spec = registry.get(call.name)
    if spec is None:
        evidence('pending', executed=False)
        return denied(failure(call, 'unknown tool: ' + call.name, 'unknown-tool'), 'failed')
    invalid = registry.validate_arguments(call)
    if invalid is not None:
        evidence('pending', executed=False)
        return denied(invalid, 'skipped')
    hook_notes = ()
    if hooks and not deferred:
        plan = run_before_tool_call(hooks, spec.name, call.arguments, protected=RESERVED, stopped=stopped)
        if stopped():
            return None
        if plan.records:
            identity['hookDecisions'] = [{'plugin_id': row.plugin_id, 'action': row.action} for row in plan.records]
        if plan.arguments is not call.arguments:
            call = ToolCall(call.id, call.name, plan.arguments)
            identity['arguments'] = call.arguments
            invalid = registry.validate_arguments(call)
        hook_notes = plan.notes
        deferred.extend(checkpoint())
        if stopped():
            return None
        evidence('pending', executed=False)
        if deferred:
            return denied(failure(call, '插件处理期间有新要求到达；请重新规划', 'cancelled'), 'skipped')
        if plan.error:
            result = failure(call, plan.error, 'before-tool-call')
            evidence('rejected', executed=False, error=result.error + (f' {plan.detail}' if plan.detail else ''))
            emit_tool({'type': 'tool_call', 'status': 'error', 'name': call.name,
                       'callId': call.id, 'round': round_idx, 'ok': False})
            return result
        if invalid is not None:
            return denied(invalid, 'skipped')
    else:
        evidence('pending', executed=False)
    invalid, escalation = prepare_escalation(call, spec)
    if invalid is not None:
        return denied(invalid)
    if escalation is None:
        return _tool_attempt_inner(call, registry, round_idx, deferred, checkpoint, stopped,
            emit_tool, request_approval, evidence, executor=executor, hook_notes=hook_notes)
    deferred.extend(checkpoint())
    if stopped():
        evidence('cancelled', executed=False, error='Cancelled before approval')
        return None
    if deferred:
        return denied(failure(call, '新要求已经到达；请重新规划', 'cancelled'), 'skipped')
    interaction = _confirmation_payload(call, spec, round_idx)
    from personai.security.injection import should_escalate, escalation_reason
    taint_reason = (escalation_reason() + '\n') if should_escalate(call.name) else ''
    scope = '在本会话工作区写入' if escalation['requestedMode'] == 'workspace-write' else '访问工作区外的文件'
    interaction.update(title='允许这一次文件操作？', message=(taint_reason + f"{escalation['reason']}\n"
        f"请求范围：{scope}\n工作区：{escalation['root']}\n"
        "仅批准这一次完全相同的操作，不改变会话权限。软件层校验，不是操作系统沙箱。"),
        filePolicy=deepcopy(escalation), strongConfirm=True)
    _with_notes(interaction, list(hook_notes))
    approval_target = ApprovalTarget.capture(call, spec)
    evidence('waiting', executed=False)
    # The runtime registers the interaction before publishing its waiting event.
    approval = request_file_approval(interaction, request_approval, policy=escalation['approval'])
    emit_tool({**interaction, 'status': {'allowed-once': 'approved', 'cancelled': 'cancelled',
        'rejected': 'rejected', 'unavailable': 'rejected'}[approval.outcome], 'outcome': approval.outcome})
    deferred.extend(checkpoint())
    if stopped() or approval.outcome == 'cancelled':
        evidence('cancelled', executed=False, error='Cancelled before execution')
        return None
    if approval.outcome != 'allowed-once':
        return denied(failure(call, approval.content or approval.outcome, approval.outcome))
    if deferred:
        return denied(failure(call, '审批期间有新要求到达；请重新规划', 'cancelled'), 'skipped')
    if not approval_target.matches(call, registry.get(call.name)):
        return denied(failure(call, '审批期间操作或工具已变化，操作未执行', 'rejected'))
    try:
        if current_policy()['revision'] != escalation['revision']:
            return denied(failure(call, '审批期间会话权限已变化，操作未执行', 'rejected'))
    except (ValueError, OSError) as exc:
        return denied(failure(call, str(exc)))
    with one_call(escalation['requestedMode']):
        return _tool_attempt_inner(call, registry, round_idx, deferred, checkpoint, stopped,
            emit_tool, request_approval, evidence)


def _tool_attempt_inner(call, registry, round_idx, deferred, checkpoint, stopped,
                  emit_tool, request_approval, evidence, *, executor=None, hook_notes=()):
    spec = registry.get(call.name)
    validation = registry.validate_arguments(call) if spec is not None else None
    is_question = spec is not None and spec.name == ASK_USER_TOOL
    from .policy_engine import get_policy_engine, PermissionOutcome
    from .approval import request as request_tool_approval, ApprovalTarget, authorized_rule, remember_write
    permission = get_policy_engine().evaluate(call, spec) if validation is None else None
    if permission is not None and permission.outcome == PermissionOutcome.DENY:
        denial = permission.rejection(call)
        evidence('rejected' if permission.code in ('denial', 'approval-disabled', 'approval-unavailable') else 'failed',
                 executed=False, error=denial.error)
        if permission.code in ('approval-disabled', 'approval-unavailable'):
            # Preserve the terminal confirmation event consumed by channel/UI
            # adapters, without opening an approval that cannot be answered.
            interaction = _confirmation_payload(call, spec, round_idx)
            emit_tool({**interaction, 'status': 'rejected', 'decision': 'reject',
                       'strongConfirm': permission.strong_confirm,
                       'message': permission.message, 'permissionCode': permission.code,
                       'outcome': 'unavailable' if permission.code == 'approval-unavailable' else 'rejected'})
        emit_tool({'type': 'tool_call', 'status': 'error', 'name': call.name,
                   'callId': call.id, 'round': round_idx, 'ok': False,
                   'permissionCode': permission.code,
                   **({'outcome': 'unavailable'} if permission.code == 'approval-unavailable' else {})})
        return denial
    decision, response_content, interaction_id = "approve", "", ""
    approval_target = None
    remember = ''
    rule = permission.remembered_rule if permission is not None else None
    auto_write = bool(permission and permission.required_mode == 'workspace-write'
                      and rule and rule[2] == 'allow' and not permission.tainted and not hook_notes)
    if (not deferred and not auto_write and permission is not None
            and (permission.outcome == PermissionOutcome.ASK or hook_notes)):
        interaction = _confirmation_payload(call, spec, round_idx)
        interaction['strongConfirm'] = permission.strong_confirm
        approval_target = ApprovalTarget.capture(call, spec)
        if permission.required_mode:
            scope = ('在本会话工作区写入' if permission.required_mode == 'workspace-write'
                     else '访问工作区外的文件')
            reason = ('当前工作区文件只读，本次操作需要写入权限。'
                      if permission.required_mode == 'workspace-write' else
                      '目标超出会话工作区；一次完全文件访问也会永久关闭该会话的联网工具。')
            taint_reason = (permission.message + '\n') if permission.tainted else ''
            interaction.update(
                title='允许这一次文件操作？',
                message=(taint_reason + reason + f"\n请求范围：{scope}\n"
                         f"工作区：{permission.policy_root}\n"
                         "仅批准这一次完全相同的操作，不改变会话权限。软件层校验，不是操作系统沙箱。"),
                filePolicy={
                    'root': permission.policy_root,
                    'mode': permission.policy_mode,
                    'requestedMode': permission.required_mode,
                    'revision': permission.policy_revision,
                    'approval': permission.approval_policy,
                },
                resources=[{'path': item.path, 'access': item.access}
                           for item in permission.resources],
                strongConfirm=True,
            )
        elif permission.tainted:
            interaction['risk'] = 'high'
            interaction['reason'] = permission.message
            interaction['message'] = f"{permission.message}\n{interaction['message']}"
        if permission.rule_directory and permission.required_mode == 'workspace-write' and not hook_notes:
            interaction['approvalScope'] = {
                'tool': call.name,
                'directory': permission.rule_directory,
            }
            interaction['title'] = '允许写入文件？'
            detail = interaction.get('detail') or ''
            label = interaction['action'].get('label', call.name)
            interaction['message'] = (f'工具：{label}\n目录：{permission.rule_directory}\n'
                                      '可仅允许这次操作，或记住此工具在该目录的写入权限。')
            if call.name == 'write_file':
                interaction['message'] += '\n此工具也可覆盖已经读取过的文件。'
            if detail:
                interaction['message'] += '\n\n' + detail
        notes = _confirmation_notes(spec, registry)
        if permission.tainted:
            # The escalation reason above already reports the injection hit.
            notes = [note for note in notes if not note.startswith("检测：")]
        _with_notes(interaction, [*hook_notes, *notes])
        interaction_id = str(interaction['interactionId'])
        evidence('waiting', executed=False)
        approval = request_tool_approval(interaction, request_approval,
                                        policy=permission.approval_policy, allow_unbound=True)
        decision, response_content = approval.decision, approval.content
        remember = approval.remember
        emit_tool({**interaction, 'status': {
            'approve': 'approved', 'reject': 'rejected', 'revise': 'revised', 'cancel': 'cancelled',
        }[decision], 'decision': decision, 'outcome': approval.outcome})
    deferred.extend(checkpoint())
    if stopped() or decision == "cancel":
        evidence("cancelled", executed=False, error="Cancelled before execution")
        return None
    duration, executed = None, False

    def finish(result, duration, executed, status):
        ref = evidence(status, executed=executed, durationMs=duration,
                       resultSummary="用户已回答" if is_question and result.ok else result.content,
                       error=result.error,
                       artifacts=result.artifacts if result.ok and executed else [])
        if isinstance(ref, str):
            result.command_output_ref = ref
        emit_tool({"type": "tool_call", "status": "done" if result.ok else "error",
                   "name": call.name, "callId": call.id, "interactionId": interaction_id,
                   "ok": result.ok, "round": round_idx})
        return result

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
                            error="操作未获授权，未执行：" + (response_content or "用户未批准") +
                            " 不得声称已成功，也不要反复尝试。")
    elif approval_target is not None and not approval_target.matches(call, registry.get(call.name)):
        status = 'rejected'
        result = ToolResult(False, '', '审批期间操作或工具已变化，操作未执行', name=call.name, call_id=call.id)
    elif permission is not None and permission.required_mode:
        # B1: resume the original call; never ask the model to repeat it with
        # permission fields. The pre-approval fingerprint prevents a mutated
        # call from being treated as a fresh operation under the override.
        from .file_sandbox import current_policy, failure, one_call
        try:
            policy = current_policy()
            if policy['revision'] != permission.policy_revision:
                raise ValueError('审批期间会话权限已变化，操作未执行')
            if remember:
                latest = get_policy_engine().evaluate(call, spec)
                if latest.authorization_key() != permission.authorization_key() or not latest.rule_directory:
                    raise ValueError('审批期间文件或规则已变化，操作未执行')
                remember_write(latest, spec.name, workspace=remember == 'approve_workspace', stopped=stopped)
        except (ValueError, OSError) as exc:
            status, result = "rejected", failure(call, str(exc), 'rejected')
        else:
            with authorized_rule(permission if auto_write else None), one_call(permission.required_mode):
                return _tool_attempt_inner(call, registry, round_idx, deferred, checkpoint,
                    stopped, emit_tool, request_approval, evidence, executor=executor)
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
        def execute():
            from personai.security.injection import turn_tainted
            started = time.perf_counter()
            from .approval import authorized_call
            try:
                with authorized_call(spec, permission):
                    result = registry.execute(call, should_stop=stopped)
            except QuestionTimedOut as exc:
                evidence("failed", executed=True, error=str(exc))
                raise
            return result, int((time.perf_counter() - started) * 1000), turn_tainted()

        if executor is not None:
            return _PendingToolAttempt(executor.submit(copy_context().run, execute), finish)
        result, duration, _tainted = execute()
        executed = result.handler_executed
        status = "completed" if result.ok else "failed"
        if is_question and stopped():
            status = "cancelled"
    return finish(result, duration, executed, status)


def _can_parallel_search(call: ToolCall, registry: ToolRegistry) -> bool:
    from personai.security.injection import turn_tainted
    spec = registry.get(call.name)
    return bool(call.name == 'web_search' and spec is not None and not turn_tainted()
                and not spec.requires_confirmation and not spec.strong_confirmation
                and spec.argument_error is None and spec.confirmation_message is None)


def _parallel_search_pair(calls, registry, round_idx, deferred, checkpoint, stopped,
                          emit_tool, request_approval, on_tool_evidence):
    # Caller opts in only after pinning the group's builtin read-only handlers.
    # A pair is planned before either result is exposed. No later batch starts
    # until both outputs have been scanned in the original ContextVar context.
    attempts, results, failure = [], [], None
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix='personai-search') as executor:
        try:
            for call in calls:
                deferred.extend(checkpoint())
                if stopped():
                    break
                attempts.append(_tool_attempt(call, registry, round_idx, deferred, checkpoint,
                    stopped, emit_tool, request_approval, on_tool_evidence, executor=executor))
        except Exception as exc:
            failure = exc
        # Drain and journal every started handler even after cancellation or an
        # evidence failure; no orphan search may outlive the runtime's context.
        for attempt in attempts:
            try:
                results.append(attempt.resolve() if isinstance(attempt, _PendingToolAttempt) else attempt)
            except Exception as exc:
                if failure is None:
                    failure = exc
        if failure is not None:
            raise failure
    return results


@bind_environment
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
    pause_on_budget: bool = False,
    parallel_searches: bool = False,
    approval_available: Optional[bool] = None,
    tool_hooks: BeforeToolCallHooks | None = None,
    model_location: str = "unknown",
    stream_result_fn: Optional[CompleteFn] = None,
    on_response_reset: Optional[Callable[[], None]] = None,
) -> str:
    """Run tool rounds then return final assistant text.

    - Tool rounds use `stream_result_fn` if supplied, otherwise `complete_fn`.
      Both return settled structured calls before any tool is dispatched.
    - All max_rounds rounds may execute tools. An answer in the final round
      earns one additional model round without another question. On exhaustion,
      a persistent runtime can pause; other callers finalize once without tools.
    - Mutates a shallow copy of messages; caller keeps original list intact.
    - Optional group search pairs overlap only handlers, never approvals/events.
    """
    if max_rounds < 1:
        max_rounds = 1
    # 每轮清掉上一轮的污染标记：工具环整轮跑在同一上下文里，标记不该跨轮串味
    from personai.security.injection import reset_taint, MODEL_LOCATIONS
    from personai.tools.web import reset_search_failures

    reset_taint()
    reset_search_failures()
    # Where the model runs, for the confirmation-card note on where tool output
    # goes. Anything unexpected is treated as unknown, which reads as "may be sent".
    _model_location.set(model_location if model_location in MODEL_LOCATIONS else "unknown")
    working: list[dict[str, Any]] = list(messages)
    # 0015: deferred tools are sent in full only after activation within this
    # run. The activation tool is added to this round's registry (a copy the
    # caller built for this turn), never to the shared registry.
    from .activation import ACTIVATE_TOOL, activate_tool_spec
    activated: set[str] = set()
    if any(getattr(spec, "deferred", False) for spec in registry.list_specs()) and registry.get(ACTIVATE_TOOL) is None:
        # Copy first: the caller's registry is not ours to change.
        registry = registry.copy()
        registry.register(activate_tool_spec(lambda: registry))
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

    from .file_sandbox import runtime_snapshot, runtime_capability_snapshot
    from .capabilities import file_tool
    has_file_tools = any(file_tool(spec) for spec in registry.list_specs())
    can_ask = registry.get(ASK_USER_TOOL) is not None
    continue_after_answer = False
    last_policy_snapshot = None
    reason = "已达到本次工具请求轮数上限，但已经拿到的工具结果仍然有效。"
    for round_idx in range(max_rounds + int(can_ask)):
        after_budget = round_idx == max_rounds
        if after_budget and not continue_after_answer:
            break
        round_registry = registry.without({ASK_USER_TOOL}) if after_budget else registry
        incoming = checkpoint()
        if incoming:
            working = _without_legacy_advice(working)
            working.extend(incoming)
        if stopped():
            return ""

        snapshot = runtime_snapshot() if has_file_tools else runtime_capability_snapshot()
        if snapshot is not None and snapshot != last_policy_snapshot:
            working.append(snapshot)
            last_policy_snapshot = snapshot
        schemas, _ = round_registry.split_for_activation(activated)
        preview = _ReplyPreview(on_delta, on_response_reset)
        invoke = stream_result_fn or complete_fn
        options = {**ckw, "tools": schemas, "tool_choice": "auto"}
        if stream_result_fn is not None:
            options["on_delta"] = preview.feed
        try:
            result = invoke(working, **options)
        except (ToolEvidenceError, ToolBudgetReached):
            preview.clear()
            raise
        except Exception as exc:  # noqa: BLE001
            preview.clear()
            if isinstance(exc, (RequestCancelled, RequestDeadlineExceeded)) or network.is_transport_error(exc):
                raise
            # A plain request cannot repair an unavailable/auth-failing/rate-limited endpoint.
            # Keep the compatibility fallback for tool-schema rejection (400/422) only.
            if isinstance(exc, ProviderHTTPError) and exc.status_code not in (400, 422):
                raise
            _log.warning("tool-aware complete failed: %s", exc)
            raise ToolLoopError(
                "本轮工具模型请求失败，未执行该请求的新操作。", working,
            ) from exc

        incoming = checkpoint()
        if stopped():
            return ""
        if incoming:
            preview.clear()
            working = _without_legacy_advice(working)
            working.extend(incoming)
            # The plan was computed before the new requirement. Ask again
            # before executing any of its tool calls.
            continue

        if isinstance(result, ChatCompletionResult) and result.has_tool_calls:
            preview.clear()
            working.append(_assistant_tool_call_message(result))
            deferred: list[dict[str, Any]] = []
            question_index = next((index for index, call in enumerate(result.tool_calls)
                                   if call.name.strip() == ASK_USER_TOOL), None) if can_ask else None
            call_index = 0
            while call_index < len(result.tool_calls):
                deferred.extend(checkpoint())
                if stopped():
                    return ""
                pair = result.tool_calls[call_index:call_index + 2]
                hooks = tool_hooks.for_tool(pair[0].name) if tool_hooks else ()
                if (question_index is None and parallel_searches and not deferred and not hooks and len(pair) == 2
                        and all(_can_parallel_search(call, registry) for call in pair)
                        and not (tool_hooks and tool_hooks.for_tool(pair[1].name))):
                    batch = _parallel_search_pair(pair, registry, round_idx, deferred, checkpoint,
                        stopped, emit_tool, request_approval, on_tool_evidence)
                    for tool_result in batch:
                        if tool_result is None:
                            return ""
                        working.append(tool_result.as_tool_message())
                    call_index += 2
                    continue
                call = result.tool_calls[call_index]
                skip_reason = ""
                if question_index is not None:
                    if after_budget:
                        skip_reason = "回答后的最后一次工具请求不能再次提问；本批未执行。"
                    elif call_index != question_index:
                        skip_reason = "本批含有用户提问；此调用未执行，请根据回答重新规划。"
                tool_result = _tool_attempt(
                    call, round_registry, round_idx, deferred, checkpoint, stopped,
                    emit_tool, request_approval, on_tool_evidence, skip_reason=skip_reason, hooks=hooks,
                )
                if tool_result is None:
                    return ""
                if call_index == question_index and tool_result.ok:
                    continue_after_answer = round_idx == max_rounds - 1
                if call.name == ACTIVATE_TOOL and tool_result.ok:
                    # Sent in full from the next request on, not this one.
                    requested = str((call.arguments or {}).get("name") or "").strip()
                    if requested:
                        activated.add(requested)
                working.append(tool_result.as_tool_message())
                call_index += 1
            if deferred:
                working = _without_legacy_advice(working)
                working.extend(deferred)
            continue

        content = result.content if isinstance(result, ChatCompletionResult) else result
        if not str(content or "").strip():
            preview.clear()
            reason = "模型在工具阶段没有提供最终答复。"
            break
        try:
            final = _checked_reply(result)
        except ToolReplyError as exc:
            preview.clear()
            raise ToolLoopError(str(exc), working) from exc
        preview.finish(final)
        return final

    working.extend(checkpoint())
    if stopped():
        return ""

    if pause_on_budget and reason == "已达到本次工具请求轮数上限，但已经拿到的工具结果仍然有效。":
        raise ToolBudgetReached(max_rounds, working)

    def invoke(final_messages):
        if stream_fn is not None:
            return _buffered_stream(stream_fn, final_messages, should_stop=should_stop, **skw)
        return complete_fn(final_messages, **ckw)

    return _final_answer(
        working, registry=registry, invoke=invoke, reason=reason,
        on_delta=on_delta, should_stop=should_stop,
    )
