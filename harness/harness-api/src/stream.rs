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
///
/// 全部取自服务端返回的 `usage`，不做本地估算——提供方是唯一权威。
/// DeepSeek 会把用量附在最后一个内容帧上，字段对应关系见
/// `harness-core` 的 `provider/openai/translate.rs`。
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Usage {
    /// 输入 token 合计（= 命中缓存 + 未命中缓存）。
    pub prompt_tokens: u32,
    /// 输出 token 合计（含推理 token）。
    pub completion_tokens: u32,
    pub total_tokens: u32,
    /// 命中前缀缓存的输入 token。
    pub cached_tokens: u32,
    /// 未命中前缀缓存的输入 token。
    pub cache_miss_tokens: u32,
    /// 输出中的推理 token（thinking 模式）。
    pub reasoning_tokens: u32,
}

impl Usage {
    /// 缓存命中率（0.0–1.0）；没有输入 token 时返回 0。
    ///
    /// 用它判断前缀是否被复用：命中率突然掉到 0 通常意味着历史被改写，
    /// 而这恰好是压缩策略最容易造成的副作用。
    pub fn cache_hit_ratio(&self) -> f64 {
        if self.prompt_tokens == 0 {
            return 0.0;
        }

        f64::from(self.cached_tokens) / f64::from(self.prompt_tokens)
    }

    /// 是否携带了任何用量数据。
    ///
    /// 部分兼容端点不返回 `usage`，此时整个结构保持为零值。
    pub fn is_empty(&self) -> bool {
        self.total_tokens == 0
    }

    /// 合并两次用量（多轮累计）。
    pub fn merge(self, other: Self) -> Self {
        Self {
            prompt_tokens: self.prompt_tokens + other.prompt_tokens,
            completion_tokens: self.completion_tokens + other.completion_tokens,
            total_tokens: self.total_tokens + other.total_tokens,
            cached_tokens: self.cached_tokens + other.cached_tokens,
            cache_miss_tokens: self.cache_miss_tokens + other.cache_miss_tokens,
            reasoning_tokens: self.reasoning_tokens + other.reasoning_tokens,
        }
    }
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
