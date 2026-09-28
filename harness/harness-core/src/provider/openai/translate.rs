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

fn to_usage(usage: &super::wire::WireUsage) -> Usage {
    let cached_tokens = usage
        .prompt_cache_hit_tokens
        .or_else(|| usage.prompt_tokens_details.as_ref().map(|detail| detail.cached_tokens))
        .unwrap_or(0);

    Usage {
        prompt_tokens: usage.prompt_tokens,
        completion_tokens: usage.completion_tokens,
        total_tokens: usage.total_tokens,
        cached_tokens,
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

/// 把提供方专有字段合进请求体的 `extra`。
#[cfg(test)]
mod tests {
    use super::*;
    use harness_api::message::Role;

    #[test]
    fn translates_text_and_reasoning_deltas() {
        let frame = r#"{"choices":[{"index":0,"delta":{"reasoning_content":"想一想","content":"你"}}]}"#;

        let FrameOutcome::Chunks(chunks) = translate_frame(frame).unwrap() else {
            panic!("不应结束");
        };

        // 推理先于正文，与模型产出的顺序一致
        assert_eq!(chunks[0], StreamChunk::ReasoningDelta("想一想".into()));
        assert_eq!(chunks[1], StreamChunk::TextDelta("你".into()));
    }

    #[test]
    fn skips_empty_deltas() {
        // DeepSeek 首帧常是 content:null + reasoning_content:""
        let frame = r#"{"choices":[{"index":0,"delta":{"role":"assistant","content":null,"reasoning_content":""}}]}"#;

        let FrameOutcome::Chunks(chunks) = translate_frame(frame).unwrap() else {
            panic!("不应结束");
        };

        assert!(chunks.is_empty());
    }

    #[test]
    fn detects_done_marker() {
        assert_eq!(translate_frame(" [DONE] ").unwrap(), FrameOutcome::Done);
        assert_eq!(
            translate_frame("").unwrap(),
            FrameOutcome::Chunks(Vec::new())
        );
    }

    #[test]
    fn translates_tool_call_deltas_incrementally() {
        let first = r#"{"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"call_1","type":"function","function":{"name":"weather","arguments":""}}]}}]}"#;
        let second = r#"{"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"function":{"arguments":"{\"city\":"}}]}}]}"#;

        let FrameOutcome::Chunks(chunks) = translate_frame(first).unwrap() else {
            panic!()
        };
        assert_eq!(
            chunks[0],
            StreamChunk::ToolCallDelta {
                index: 0,
                id: Some("call_1".into()),
                name: Some("weather".into()),
                arguments: String::new(),
            }
        );

        let FrameOutcome::Chunks(chunks) = translate_frame(second).unwrap() else {
            panic!()
        };
        assert_eq!(
            chunks[0],
            StreamChunk::ToolCallDelta {
                index: 0,
                id: None,
                name: None,
                arguments: "{\"city\":".into(),
            }
        );
    }

    #[test]
    fn orders_usage_before_finish_within_one_frame() {
        // DeepSeek 把用量附在最后一个内容帧上，没有独立 usage 帧
        let frame = r#"{"choices":[{"index":0,"delta":{"content":"完"},"finish_reason":"stop"}],"usage":{"prompt_tokens":10,"completion_tokens":2,"total_tokens":12,"prompt_cache_hit_tokens":4}}"#;

        let FrameOutcome::Chunks(chunks) = translate_frame(frame).unwrap() else {
            panic!()
        };

        assert_eq!(chunks[0], StreamChunk::TextDelta("完".into()));
        assert_eq!(
            chunks[1],
            StreamChunk::Usage(Usage {
                prompt_tokens: 10,
                completion_tokens: 2,
                total_tokens: 12,
                cached_tokens: 4,
            })
        );
        assert_eq!(chunks[2], StreamChunk::Finish(FinishReason::Stop));
    }

    #[test]
    fn reads_openai_style_cached_tokens() {
        let frame = r#"{"choices":[],"usage":{"prompt_tokens":10,"completion_tokens":1,"total_tokens":11,"prompt_tokens_details":{"cached_tokens":6}}}"#;

        let FrameOutcome::Chunks(chunks) = translate_frame(frame).unwrap() else {
            panic!()
        };

        assert_eq!(
            chunks[0],
            StreamChunk::Usage(Usage {
                prompt_tokens: 10,
                completion_tokens: 1,
                total_tokens: 11,
                cached_tokens: 6,
            })
        );
    }

    #[test]
    fn tolerates_unknown_fields_in_frames() {
        let frame = r#"{"id":"x","object":"chat.completion.chunk","vendor_note":"hi","choices":[{"index":0,"delta":{"content":"ok"}}]}"#;
        assert!(translate_frame(frame).is_ok());
    }

    #[test]
    fn reports_malformed_frame() {
        let err = translate_frame("{not json").unwrap_err();
        assert_eq!(err.code(), "MALFORMED_RESPONSE");
    }

    #[test]
    fn projects_messages_without_reasoning_by_default() {
        let message = Message::assistant("答案").with_reasoning("推理");
        let wire = to_wire_message(&message, false);

        assert_eq!(wire.role, "assistant");
        assert_eq!(wire.content.as_deref(), Some("答案"));
        assert!(wire.reasoning_content.is_none());
    }

    #[test]
    fn projects_reasoning_when_enabled() {
        let message = Message::assistant("答案").with_reasoning("推理");
        let wire = to_wire_message(&message, true);

        assert_eq!(wire.reasoning_content.as_deref(), Some("推理"));
    }

    #[test]
    fn projects_tool_call_round_trip() {
        let message = Message {
            role: Role::Assistant,
            content: String::new(),
            reasoning: Some("先查".into()),
            tool_calls: vec![harness_api::tool::ToolCall::new("call_1", "weather", "{\"city\":\"SZ\"}")],
            tool_call_id: None,
        };

        let wire = to_wire_message(&message, true);
        let call = &wire.tool_calls[0];

        assert_eq!(call.id, "call_1");
        assert_eq!(call.kind, "function");
        assert_eq!(call.function.name, "weather");
        assert_eq!(call.function.arguments, "{\"city\":\"SZ\"}");
        assert_eq!(wire.reasoning_content.as_deref(), Some("先查"));
    }

    #[test]
    fn projects_tool_specs() {
        let tools = vec![ToolSpec::without_parameters("now", "当前时间")];
        let wire = to_wire_tools(&tools);

        assert_eq!(wire[0].kind, "function");
        assert_eq!(wire[0].function.name, "now");
        assert_eq!(wire[0].function.parameters["type"], "object");
    }

    #[test]
    fn extracts_error_message_from_envelope() {
        let body = r#"{"error":{"message":"Authentication Fails","code":"invalid_request_error"}}"#;
        assert_eq!(error_detail(body), "Authentication Fails");
    }

    #[test]
    fn falls_back_to_raw_body_for_non_json_errors() {
        assert_eq!(error_detail("  <html>502</html> "), "<html>502</html>");
    }
}
