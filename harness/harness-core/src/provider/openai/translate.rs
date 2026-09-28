//! 领域类型 ↔ OpenAI 兼容线格式的翻译。
//!
//! 这一层承担两件事：把领域消息投影成请求体；把 SSE 帧投影成分片。
//! 协议里那些"看起来该在上层处理"的细节都收敛在这里，例如：
//!
//! - `[DONE]` 是流的结束标记，不是 JSON；
//! - DeepSeek 的用量统计附在**最后一个内容帧**上，没有独立的 usage 帧；
//! - 同一帧里内容与 `finish_reason` 可能并存，分片顺序必须是「内容 → usage → finish」。

use super::wire::{
    ChatCompletionChunk, WireFunctionCall, WireMessage, WireTool, WireToolCall, WireToolFunction,
};
use harness_api::error::ProviderError;
use harness_api::message::Message;
use harness_api::stream::{FinishReason, StreamChunk, Usage};
use harness_api::tool::ToolSpec;

/// 一帧的翻译结果。
#[derive(Debug, Clone, PartialEq)]
pub enum FrameOutcome {
    /// 该帧翻译出的分片，可能为空（例如只带 role 的首帧）。
    Chunks(Vec<StreamChunk>),
    /// 收到 `[DONE]`，流结束。
    Done,
}

/// 把一条领域消息投影成请求体里的消息。
///
/// `send_reasoning_content` 控制是否回传推理内容：DeepSeek 在 thinking 模式下
/// **要求**带工具调用的助手消息回传它，而多数兼容端点并不认识这个字段，
/// 因此由适配器配置决定，默认关闭。
pub fn to_wire_message(message: &Message, send_reasoning_content: bool) -> WireMessage {
    let content = if message.content.is_empty() {
        None
    } else {
        Some(message.content.clone())
    };

    let reasoning_content = match (send_reasoning_content, message.reasoning.as_ref()) {
        (true, Some(reasoning)) if !reasoning.is_empty() => Some(reasoning.clone()),
        _ => None,
    };

    let tool_calls = message
        .tool_calls
        .iter()
        .map(|call| WireToolCall {
            id: call.id.clone(),
            kind: "function",
            function: WireFunctionCall {
                name: call.name.clone(),
                arguments: call.arguments.clone(),
            },
        })
        .collect();

    WireMessage {
        role: message.role.as_str().to_string(),
        content,
        reasoning_content,
        tool_calls,
        tool_call_id: message.tool_call_id.clone(),
    }
}

/// 把工具声明投影成请求体里的工具列表。
pub fn to_wire_tools(tools: &[ToolSpec]) -> Vec<WireTool> {
    tools
        .iter()
        .map(|tool| WireTool {
            kind: "function",
            function: WireToolFunction {
                name: tool.name.clone(),
                description: tool.description.clone(),
                parameters: tool.parameters.clone(),
            },
        })
        .collect()
}

/// 把一帧的 `data:` 内容翻译成分片。
pub fn translate_frame(data: &str) -> Result<FrameOutcome, ProviderError> {
    let trimmed = data.trim();

    if trimmed.is_empty() {
        return Ok(FrameOutcome::Chunks(Vec::new()));
    }

    if trimmed == "[DONE]" {
        return Ok(FrameOutcome::Done);
    }

    let chunk: ChatCompletionChunk = serde_json::from_str(trimmed).map_err(|err| {
        ProviderError::MalformedResponse(format!("无法解析流式帧：{err}；原始内容：{}", brief(trimmed)))
    })?;

    let mut chunks = Vec::new();
    let mut finish_reasons = Vec::new();

    for choice in chunk.choices {
        if let Some(reasoning) = choice.delta.reasoning_content
            && !reasoning.is_empty()
        {
            chunks.push(StreamChunk::ReasoningDelta(reasoning));
        }

        if let Some(content) = choice.delta.content
            && !content.is_empty()
        {
            chunks.push(StreamChunk::TextDelta(content));
        }

        for call in choice.delta.tool_calls {
            let function = call.function.unwrap_or_default();

            chunks.push(StreamChunk::ToolCallDelta {
                index: call.index,
                id: call.id,
                name: function.name,
                arguments: function.arguments.unwrap_or_default(),
            });
        }

        if let Some(reason) = choice.finish_reason {
            finish_reasons.push(FinishReason::from_wire(&reason));
        }
    }

    // 协议顺序：usage 先于 finish
    if let Some(usage) = chunk.usage {
        chunks.push(StreamChunk::Usage(to_usage(&usage)));
    }

    for reason in finish_reasons {
        chunks.push(StreamChunk::Finish(reason));
    }

    Ok(FrameOutcome::Chunks(chunks))
}

/// 从非 2xx 响应体里提取可读错误说明。
pub fn error_detail(body: &str) -> String {
    match serde_json::from_str::<super::wire::ErrorEnvelope>(body) {
        Ok(envelope) => envelope.detail(body),
        Err(_) => body.trim().to_string(),
    }
}

/// 把线格式用量投影成契约用量。
///
/// 两个口径并存：DeepSeek 直接给 `prompt_cache_hit_tokens` / `prompt_cache_miss_tokens`，
/// OpenAI 把它们放在 `prompt_tokens_details.cached_tokens` 里。两条都认，
/// 服务端没给未命中数时用「输入 − 命中」推算。
fn to_usage(usage: &super::wire::WireUsage) -> Usage {
    let cached_tokens = usage
        .prompt_cache_hit_tokens
        .or_else(|| usage.prompt_tokens_details.as_ref().map(|detail| detail.cached_tokens))
        .unwrap_or(0);

    let cache_miss_tokens = usage
        .prompt_cache_miss_tokens
        .unwrap_or_else(|| usage.prompt_tokens.saturating_sub(cached_tokens));

    let reasoning_tokens = usage
        .completion_tokens_details
        .as_ref()
        .map(|detail| detail.reasoning_tokens)
        .unwrap_or(0);

    Usage {
        prompt_tokens: usage.prompt_tokens,
        completion_tokens: usage.completion_tokens,
        total_tokens: usage.total_tokens,
        cached_tokens,
        cache_miss_tokens,
        reasoning_tokens,
    }
}

/// 日志与错误信息里只放片段，避免把整帧塞进错误链。
fn brief(text: &str) -> String {
    const LIMIT: usize = 200;

    if text.chars().count() <= LIMIT {
        return text.to_string();
    }

    let head: String = text.chars().take(LIMIT).collect();
    format!("{head}…")
}
