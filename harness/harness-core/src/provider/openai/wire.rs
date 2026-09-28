//! OpenAI 兼容协议的线格式。
//!
//! 这些结构体只服务于序列化，不外泄到 crate 之外：领域类型 ↔ 线格式的翻译在
//! [`super::translate`] 完成。
//!
//! 响应结构体一律带 `#[serde(default)]` 与 `extra` 兜底——各家「OpenAI 兼容」实现
//! 字段有出入（Ollama、LM Studio、国内厂商），多余字段不能导致解析失败，
//! 缺失字段也不能直接崩。

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

/// 请求体。
#[derive(Debug, Serialize)]
pub struct ChatCompletionRequest {
    pub model: String,
    pub messages: Vec<WireMessage>,
    pub stream: bool,
    /// 让服务端在流里回报用量；不是所有实现都支持。
    #[serde(skip_serializing_if = "Option::is_none")]
    pub stream_options: Option<StreamOptions>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub tools: Vec<WireTool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub temperature: Option<f32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub max_tokens: Option<u32>,
    /// 提供方专有字段，例如 DeepSeek 的 `thinking` 与 `reasoning_effort`。
    #[serde(flatten)]
    pub extra: Map<String, Value>,
}

/// `stream_options`。
#[derive(Debug, Serialize)]
pub struct StreamOptions {
    pub include_usage: bool,
}

/// 请求中的一条消息。
#[derive(Debug, Serialize)]
pub struct WireMessage {
    pub role: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub content: Option<String>,
    /// 推理内容回传位；仅适配器声明支持时才填充。
    #[serde(skip_serializing_if = "Option::is_none")]
    pub reasoning_content: Option<String>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub tool_calls: Vec<WireToolCall>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub tool_call_id: Option<String>,
}

/// 请求中回传的工具调用。
#[derive(Debug, Serialize)]
pub struct WireToolCall {
    pub id: String,
    #[serde(rename = "type")]
    pub kind: &'static str,
    pub function: WireFunctionCall,
}

/// 工具调用的函数部分。
#[derive(Debug, Serialize)]
pub struct WireFunctionCall {
    pub name: String,
    /// 原始 JSON 字符串，按模型输出原样回传。
    pub arguments: String,
}

/// 请求中声明的工具。
#[derive(Debug, Serialize)]
pub struct WireTool {
    #[serde(rename = "type")]
    pub kind: &'static str,
    pub function: WireToolFunction,
}

/// 工具声明。
#[derive(Debug, Serialize)]
pub struct WireToolFunction {
    pub name: String,
    pub description: String,
    pub parameters: Value,
}

/// 流式响应的一帧。
#[derive(Debug, Default, Deserialize)]
pub struct ChatCompletionChunk {
    #[serde(default)]
    pub choices: Vec<ChunkChoice>,
    #[serde(default)]
    pub usage: Option<WireUsage>,
    /// 未知字段的落点：吞掉而不是解析失败（各家兼容实现都会加自己的字段）。
    #[serde(flatten)]
    #[allow(dead_code)]
    pub extra: Map<String, Value>,
}

/// 一帧中的一个候选。
#[derive(Debug, Default, Deserialize)]
pub struct ChunkChoice {
    /// 候选序号；单候选场景下用不到，保留以兼容多候选响应。
    #[serde(default)]
    #[allow(dead_code)]
    pub index: u32,
    #[serde(default)]
    pub delta: ChunkDelta,
    #[serde(default)]
    pub finish_reason: Option<String>,
}

/// 增量内容。
#[derive(Debug, Default, Deserialize)]
pub struct ChunkDelta {
    #[serde(default)]
    pub content: Option<String>,
    /// thinking 模式下的推理增量。
    #[serde(default)]
    pub reasoning_content: Option<String>,
    #[serde(default)]
    pub tool_calls: Vec<ChunkToolCall>,
}

/// 增量工具调用：首帧带 id/name，后续帧只有 index 与参数片段。
#[derive(Debug, Default, Deserialize)]
pub struct ChunkToolCall {
    #[serde(default)]
    pub index: u32,
    #[serde(default)]
    pub id: Option<String>,
    #[serde(default)]
    pub function: Option<ChunkFunction>,
}

/// 增量工具调用的函数部分。
#[derive(Debug, Default, Deserialize)]
pub struct ChunkFunction {
    #[serde(default)]
    pub name: Option<String>,
    #[serde(default)]
    pub arguments: Option<String>,
}

/// 用量。
#[derive(Debug, Default, Deserialize)]
pub struct WireUsage {
    #[serde(default)]
    pub prompt_tokens: u32,
    #[serde(default)]
    pub completion_tokens: u32,
    #[serde(default)]
    pub total_tokens: u32,
    /// DeepSeek 的缓存命中字段。
    #[serde(default)]
    pub prompt_cache_hit_tokens: Option<u32>,
    /// DeepSeek 的缓存未命中字段。
    #[serde(default)]
    pub prompt_cache_miss_tokens: Option<u32>,
    /// OpenAI 口径的输入明细。
    #[serde(default)]
    pub prompt_tokens_details: Option<PromptTokensDetails>,
    /// 输出明细（推理 token 数在这里）。
    #[serde(default)]
    pub completion_tokens_details: Option<CompletionTokensDetails>,
}

/// OpenAI 口径的输入明细。
#[derive(Debug, Default, Deserialize)]
pub struct PromptTokensDetails {
    #[serde(default)]
    pub cached_tokens: u32,
}

/// OpenAI 口径的输出明细。
#[derive(Debug, Default, Deserialize)]
pub struct CompletionTokensDetails {
    #[serde(default)]
    pub reasoning_tokens: u32,
}

/// 错误响应信封。
#[derive(Debug, Default, Deserialize)]
pub struct ErrorEnvelope {
    #[serde(default)]
    pub error: Option<ErrorBody>,
}

/// 错误响应体。
#[derive(Debug, Default, Deserialize)]
pub struct ErrorBody {
    #[serde(default)]
    pub message: String,
    /// 提供方的错误码；当前只做保留，便于将来细分失败分类。
    #[serde(default)]
    #[allow(dead_code)]
    pub code: Option<Value>,
}

impl ErrorEnvelope {
    /// 取出人可读的错误说明；解析不出就退回原始响应体。
    pub fn detail(&self, raw: &str) -> String {
        match self.error.as_ref() {
            Some(body) if !body.message.trim().is_empty() => body.message.clone(),
            _ => raw.trim().to_string(),
        }
    }
}
