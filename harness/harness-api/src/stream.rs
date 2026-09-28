//! 流式分片词汇。
//!
//! 每个提供方适配器都把自己的流式协议翻译成这里的 `StreamChunk`，上层因此只面对
//! 一套词汇。协议顺序是硬约束：
//!
//! 1. `Usage` 必定先于 `Finish`；
//! 2. `Finish` 是终止分片，其后不再有任何分片；
//! 3. 工具参数在流出期间保持**原始 JSON 字符串**，拼接由上层组装器完成，不逐片解析。

use std::pin::Pin;

use futures::Stream;

use crate::error::ProviderError;

/// 一次调用的 token 用量。
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Usage {
    pub prompt_tokens: u32,
    pub completion_tokens: u32,
    pub total_tokens: u32,
    /// 命中前缀缓存的输入 token（DeepSeek 等提供方会上报）。
    pub cached_tokens: u32,
}

/// 本次生成结束的原因。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum FinishReason {
    /// 模型自然结束。
    Stop,
    /// 达到输出长度上限。
    Length,
    /// 模型请求调用工具。
    ToolCalls,
    /// 内容被安全策略截断。
    ContentFilter,
    /// 提供方自定义或未知原因，保留原始字符串。
    Other(String),
}

impl FinishReason {
    /// 从协议字段值翻译；不认识的值归入 `Other` 而不是丢弃。
    pub fn from_wire(value: &str) -> Self {
        match value {
            "stop" => Self::Stop,
            "length" => Self::Length,
            "tool_calls" | "function_call" => Self::ToolCalls,
            "content_filter" => Self::ContentFilter,
            other => Self::Other(other.to_string()),
        }
    }

    /// 协议字段值。
    pub fn as_str(&self) -> &str {
        match self {
            Self::Stop => "stop",
            Self::Length => "length",
            Self::ToolCalls => "tool_calls",
            Self::ContentFilter => "content_filter",
            Self::Other(other) => other,
        }
    }
}

/// 流式分片。
#[derive(Debug, Clone, PartialEq)]
pub enum StreamChunk {
    /// 可见文本增量。
    TextDelta(String),
    /// 推理内容增量（如 `deepseek-reasoner` 的 `reasoning_content`）。
    ReasoningDelta(String),
    /// 工具调用增量：同一 `index` 的多次分片需要按顺序拼接。
    ToolCallDelta {
        index: u32,
        /// 首片携带调用 id。
        id: Option<String>,
        /// 首片携带工具名。
        name: Option<String>,
        /// 参数片段，保持原始 JSON 字符串。
        arguments: String,
    },
    /// token 用量，先于 `Finish` 到达。
    Usage(Usage),
    /// 终止分片。
    Finish(FinishReason),
}

impl StreamChunk {
    /// 是否为终止分片。
    pub fn is_finish(&self) -> bool {
        matches!(self, Self::Finish(_))
    }

    /// 该分片是否携带可见内容（文本、推理或工具调用）。
    pub fn has_content(&self) -> bool {
        match self {
            Self::TextDelta(text) => !text.is_empty(),
            Self::ReasoningDelta(text) => !text.is_empty(),
            Self::ToolCallDelta { arguments, name, id, .. } => {
                !arguments.is_empty() || name.is_some() || id.is_some()
            }
            Self::Usage(_) | Self::Finish(_) => false,
        }
    }
}

/// 提供方返回的分片流；每一项要么是一个分片，要么是终止性的错误。
pub type ChatStream = Pin<Box<dyn Stream<Item = Result<StreamChunk, ProviderError>> + Send>>;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn finish_reason_round_trips_known_values() {
        assert_eq!(FinishReason::from_wire("stop"), FinishReason::Stop);
        assert_eq!(FinishReason::from_wire("length"), FinishReason::Length);
        assert_eq!(FinishReason::from_wire("tool_calls"), FinishReason::ToolCalls);
        assert_eq!(FinishReason::from_wire("content_filter"), FinishReason::ContentFilter);
    }

    #[test]
    fn finish_reason_keeps_unknown_values() {
        let reason = FinishReason::from_wire("insufficient_system_resource");
        assert_eq!(reason, FinishReason::Other("insufficient_system_resource".into()));
        assert_eq!(reason.as_str(), "insufficient_system_resource");
    }

    #[test]
    fn finish_chunk_is_terminal() {
        assert!(StreamChunk::Finish(FinishReason::Stop).is_finish());
        assert!(!StreamChunk::TextDelta("hi".into()).is_finish());
    }

    #[test]
    fn content_detection_ignores_empty_deltas() {
        assert!(!StreamChunk::TextDelta(String::new()).has_content());
        assert!(StreamChunk::TextDelta("a".into()).has_content());
        assert!(StreamChunk::ToolCallDelta {
            index: 0,
            id: Some("call_1".into()),
            name: None,
            arguments: String::new(),
        }
        .has_content());
        assert!(!StreamChunk::Usage(Usage::default()).has_content());
    }
}
