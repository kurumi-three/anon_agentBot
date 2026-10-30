//! OpenAI 兼容 Chat Completions 的 wire 形状。
//!
//! 只在这里出现：它们**不跨 dylib、不进契约层**，是协议族的私有实现细节。
//! 各家服务商（DeepSeek / Qwen / Moonshot / llama.cpp……）都用这套形状，
//! 方言差异通过 [`ChatRequest::extra`] 与 [`super::dialect::Dialect`] 表达。
//!
//! 请求：`model` / `messages` / `stream: false` + 方言附加字段（flatten 展开）
//! 响应：`choices[0].{message.content, message.reasoning_content, finish_reason}` + `usage`

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

/// 请求体。
///
/// `extra` 是方言的附加字段容器：DeepSeek 写 `thinking`、llama.cpp 写
/// `chat_template_kwargs`，都通过 flatten 平铺进请求体顶层，而不是为每一家
/// 改这个结构体。
#[derive(Serialize)]
pub struct ChatRequest<'a> {
    pub model: &'a str,
    pub messages: Vec<WireMessage>,
    pub stream: bool,
    #[serde(flatten)]
    pub extra: Map<String, Value>,
}

/// 一条消息：OpenAI 兼容协议只认 `role` + `content`。
///
/// 工具调用与 `reasoning_content` 暂不外发：当前没有工具，正文已足以表达多轮对话。
/// 接工具时要按各家要求把 `tool_calls` 与"带工具调用那一条助手消息的 `reasoning_content`"
/// 一并回传 —— 那是一条**整请求级**的规则，由方言在 `encode` 里判断。
#[derive(Serialize)]
pub struct WireMessage {
    pub role: &'static str,
    pub content: String,
}

/// 响应体（只取用得到的字段）。
#[derive(Deserialize)]
pub struct ChatResponse {
    pub choices: Vec<Choice>,
    pub usage: Option<WireUsage>,
}

/// 一个候选回复。
#[derive(Deserialize)]
pub struct Choice {
    pub message: ResponseMessage,
    pub finish_reason: Option<String>,
}

/// 助手消息。
#[derive(Deserialize)]
pub struct ResponseMessage {
    pub content: Option<String>,
    pub reasoning_content: Option<String>,
}

/// 用量统计。
///
/// 每一项都给默认值：后端少给一项不该让整个响应解析失败
/// （外壳是 `Option`，护不住内部字段 —— 少了 `total_tokens` 会连 `content` 一起丢掉）。
#[derive(Debug, Default, Deserialize)]
pub struct WireUsage {
    #[serde(default)]
    pub prompt_tokens: u32,
    #[serde(default)]
    pub completion_tokens: u32,
    #[serde(default)]
    pub total_tokens: u32,
}
