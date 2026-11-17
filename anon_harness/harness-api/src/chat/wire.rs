//! OpenAI 兼容 Chat Completions 的 wire 形状：不跨 dylib、是协议族的私有实现细节。
//!
//! 方言差异通过 [`ChatRequest::extra`] 与 [`super::dialect::Dialect`] 表达。
//!
//! 请求：`model` / `messages` / `stream: false` / `tools`（可选）+ 方言附加字段（flatten 展开）
//! 响应：`choices[0].{message.content, message.reasoning_content, message.tool_calls,
//! finish_reason}` + `usage`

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
    /// 输出上限（token）。`None` 时整个字段不出现，由服务端按自己的默认值决定。
    #[serde(skip_serializing_if = "Option::is_none")]
    pub max_tokens: Option<u32>,
    /// 工具声明。没有工具时**整个字段不出现** —— 部分后端拒绝空数组。
    #[serde(skip_serializing_if = "Option::is_none")]
    pub tools: Option<Vec<WireTool>>,
    #[serde(flatten)]
    pub extra: Map<String, Value>,
}

/// 一条消息。
///
/// 形状对齐 OpenAI 兼容协议：`content` 必出现（工具调用回合为 `null`），
/// 其余字段按需出现。
#[derive(Serialize)]
pub struct WireMessage {
    pub role: &'static str,
    /// 正文；只发起工具调用的助手回合为 `null`。
    ///
    /// 纯文本消息序列化成字符串，带图片的消息才用内容数组 —— 部分后端只认字符串。
    pub content: Option<WireContent>,
    /// thinking 模式的推理内容；只在请求带 `tools` 且方言支持回传时出现。
    #[serde(skip_serializing_if = "Option::is_none")]
    pub reasoning_content: Option<String>,
    /// 助手发起的工具调用（回传历史时原样带回）。
    #[serde(skip_serializing_if = "Option::is_none")]
    pub tool_calls: Option<Vec<WireToolCall>>,
    /// 工具结果消息回应的调用 id。
    #[serde(skip_serializing_if = "Option::is_none")]
    pub tool_call_id: Option<String>,
}

/// 消息内容：纯文本或内容部件数组。
#[derive(Serialize)]
#[serde(untagged)]
pub enum WireContent {
    /// 纯文本（没有图片时的默认形状）。
    Text(String),
    /// 内容部件数组（带图片时）。
    Parts(Vec<WirePart>),
}

/// 内容数组里的一项。
#[derive(Serialize)]
#[serde(tag = "type")]
pub enum WirePart {
    /// 文本部件。
    #[serde(rename = "text")]
    Text {
        /// 正文。
        text: String,
    },
    /// 图片部件：`data:` URL（base64）。
    #[serde(rename = "image_url")]
    ImageUrl {
        /// 图片地址对象。
        image_url: WireImageUrl,
    },
}

/// `image_url` 部件的内容。
#[derive(Serialize)]
pub struct WireImageUrl {
    /// `data:<mime>;base64,<...>`。
    pub url: String,
}

/// 标准 base64（带填充）：图片进 `data:` URL 用。
///
/// 契约层零第三方依赖，这段只有二十来行，不值得为它加一个 crate。
pub(super) fn base64_encode(bytes: &[u8]) -> String {
    const ALPHABET: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

    let mut out = String::with_capacity(bytes.len().div_ceil(3) * 4);

    for chunk in bytes.chunks(3) {
        let first = u32::from(chunk[0]);
        let second = chunk.get(1).copied().map(u32::from).unwrap_or(0);
        let third = chunk.get(2).copied().map(u32::from).unwrap_or(0);
        let group = (first << 16) | (second << 8) | third;

        out.push(ALPHABET[(group >> 18) as usize & 0x3F] as char);
        out.push(ALPHABET[(group >> 12) as usize & 0x3F] as char);
        out.push(if chunk.len() > 1 {
            ALPHABET[(group >> 6) as usize & 0x3F] as char
        } else {
            '='
        });
        out.push(if chunk.len() > 2 {
            ALPHABET[group as usize & 0x3F] as char
        } else {
            '='
        });
    }

    out
}

/// 一个工具声明。
#[derive(Serialize)]
pub struct WireTool {
    #[serde(rename = "type")]
    pub kind: &'static str,
    pub function: WireToolFunction,
}

/// 工具声明的函数部分。
#[derive(Serialize)]
pub struct WireToolFunction {
    /// 模型可见名（`Tool::name`）。
    pub name: &'static str,
    /// 给模型看的一句话说明（`Tool::description`）。
    pub description: &'static str,
    /// JSON Schema 对象；`None` 表示无参数（协议允许省略 `parameters`）。
    #[serde(skip_serializing_if = "Option::is_none")]
    pub parameters: Option<Value>,
}

/// 一次工具调用：请求回传与响应解析共用这个形状。
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WireToolCall {
    /// 调用 id，与后续 `role: "tool"` 消息的 `tool_call_id` 配对。
    pub id: String,
    #[serde(rename = "type")]
    pub kind: String,
    pub function: WireFunctionCall,
}

/// 被调用函数：名字 + 原始 JSON 参数。
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WireFunctionCall {
    pub name: String,
    /// 原始 JSON 字符串，**不解析** —— 模型不保证生成合法 JSON，校验归工具自己。
    pub arguments: String,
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
    /// 模型请求的工具调用；没有该字段时为 `None`。
    #[serde(default)]
    pub tool_calls: Option<Vec<WireToolCall>>,
}

/// 流式响应的一块（SSE 的 `data:` 负载）。
#[derive(Deserialize)]
pub struct StreamChunk {
    #[serde(default)]
    pub choices: Vec<StreamChoice>,
    /// 用量：只出现在最后一块（部分后端全程给 `null`）。
    #[serde(default)]
    pub usage: Option<WireUsage>,
}

/// 流式响应里的一个候选。
#[derive(Deserialize)]
pub struct StreamChoice {
    pub delta: StreamDelta,
    /// 结束原因：只出现在最后一块。
    #[serde(default)]
    pub finish_reason: Option<String>,
}

/// 流式增量：正文 / 推理内容 / 工具调用分片。
#[derive(Deserialize)]
pub struct StreamDelta {
    pub content: Option<String>,
    pub reasoning_content: Option<String>,
    #[serde(default)]
    pub tool_calls: Option<Vec<WireToolCallDelta>>,
}

/// 工具调用的流式分片：按 `index` 归并，`arguments` 是**碎片**，需要拼接。
#[derive(Deserialize)]
pub struct WireToolCallDelta {
    pub index: usize,
    pub id: Option<String>,
    pub function: Option<WireFunctionDelta>,
}

/// 函数分片：名字一般只给一次，参数按碎片到达。
#[derive(Deserialize)]
pub struct WireFunctionDelta {
    pub name: Option<String>,
    pub arguments: Option<String>,
}

/// 用量统计。每一项都给默认值：后端少给一项不该让整个响应解析失败。
#[derive(Debug, Default, Deserialize)]
pub struct WireUsage {
    #[serde(default)]
    pub prompt_tokens: u32,
    #[serde(default)]
    pub completion_tokens: u32,
    #[serde(default)]
    pub total_tokens: u32,
}
