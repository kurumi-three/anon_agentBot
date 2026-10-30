//! DeepSeek Chat Completions 的实际 wire 形状。
//!
//! 只在这里出现：它们**不跨 dylib、不进契约层**，是 DeepSeek 方言的私有实现细节。
//! 换一个后端就换一套 —— 这正是方言存在的意义。
//!
//! 与官方文档的对应关系：
//! - 请求：`model` / `messages` / `stream: false` / `thinking.type`
//! - 响应：`choices[0].{message.content, message.reasoning_content, finish_reason}` + `usage`

use serde::{Deserialize, Serialize};

/// 请求体。
#[derive(Serialize)]
pub struct ChatRequest<'a> {
    pub model: &'a str,
    pub messages: Vec<WireMessage>,
    pub stream: bool,
    pub thinking: WireThinking<'a>,
}

/// 一条消息：DeepSeek 只认 `role` + `content`。
///
/// 工具调用与 `reasoning_content` 暂不外发：当前方言没有工具，正文已足以表达多轮对话。
/// 接工具时要按官方要求把 `tool_calls` 与"带工具调用那一条助手消息的 `reasoning_content`"一并回传
/// —— 那是一条**整请求级**的规则，由方言在 `encode` 里判断，不是逐条映射能表达的。
#[derive(Serialize)]
pub struct WireMessage {
    pub role: &'static str,
    pub content: String,
}

/// 思考模式开关。
#[derive(Serialize)]
pub struct WireThinking<'a> {
    #[serde(rename = "type")]
    pub kind: &'a str,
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
