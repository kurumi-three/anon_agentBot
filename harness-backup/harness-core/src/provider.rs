//! DeepSeek Chat Completions 客户端。
//!
//! 严格对应官方接口文档 <https://api-docs.deepseek.com/api/create-chat-completion>：
//! 请求结构、SSE 分片解析与回合累积都在这里。领域类型（消息、工具、用量）来自
//! `harness-api`，本模块只负责「协议形状」与「怎么发」。

use std::collections::BTreeMap;
use std::time::Duration;

use futures::StreamExt;
use harness_api::{Message, Tool, ToolCall, Usage};
use serde::{Deserialize, Serialize};
use serde_json::Value;

/// 官方端点。
pub const BASE_URL: &str = "https://api.deepseek.com";
pub const CHAT_PATH: &str = "/chat/completions";

/// 现役模型。
pub const MODELS: [&str; 2] = ["deepseek-flash", "deepseek-v4-pro"];

/// 思考模式开关：`enabled`（默认）/ `disabled`。
#[allow(dead_code)]
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum ThinkingType {
    Enabled,
    Disabled,
}

/// 思考强度：`none` 关闭思考模式，其余开启。
#[allow(dead_code)]
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum ReasoningEffort {
    None,
    Low,
    High,
    Max,
}

/// 工具选择策略。
#[allow(dead_code)]
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum ToolChoice {
    None,
    Auto,
    Required,
}

/// 输出格式：`text`（默认）/ `json_object`。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Default)]
pub struct ResponseFormat {
    #[serde(rename = "type")]
    pub kind: ResponseFormatKind,
}

#[allow(dead_code)]
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Default)]
#[serde(rename_all = "snake_case")]
pub enum ResponseFormatKind {
    #[default]
    Text,
    JsonObject,
}

/// 思考模式开关的请求体形状。
#[derive(Debug, Serialize)]
pub struct Thinking {
    #[serde(rename = "type")]
    pub kind: ThinkingType,
}

/// 请求体，字段与官方文档一一对应；未设置的字段不序列化。
#[derive(Debug, Serialize)]
pub struct ChatRequest {
    pub model: String,
    pub messages: Vec<Message>,
    pub stream: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub stream_options: Option<StreamOptions>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub thinking: Option<Thinking>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub reasoning_effort: Option<ReasoningEffort>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub max_tokens: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub response_format: Option<ResponseFormat>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub stop: Option<Vec<String>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub temperature: Option<f32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub top_p: Option<f32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub tools: Option<Vec<Tool>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub tool_choice: Option<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub logprobs: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub top_logprobs: Option<u8>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub user_id: Option<String>,
}

#[derive(Debug, Serialize)]
pub struct StreamOptions {
    pub include_usage: bool,
}

// ============================== 流式响应 ==============================

/// 流式响应的一帧。
#[derive(Debug, Deserialize)]
pub struct Chunk {
    #[serde(default)]
    pub choices: Vec<Choice>,
    #[serde(default)]
    pub usage: Option<Usage>,
}

#[derive(Debug, Deserialize)]
pub struct Choice {
    #[serde(default)]
    pub delta: Delta,
    #[serde(default)]
    pub finish_reason: Option<String>,
}

#[derive(Debug, Default, Deserialize)]
pub struct Delta {
    #[serde(default)]
    pub content: Option<String>,
    #[serde(default)]
    pub reasoning_content: Option<String>,
    #[serde(default)]
    pub tool_calls: Vec<ToolCallChunk>,
}

/// 工具调用增量：首帧带 id 与 name，后续帧只有 index 与参数片段。
#[derive(Debug, Deserialize)]
pub struct ToolCallChunk {
    #[serde(default)]
    pub index: u32,
    #[serde(default)]
    pub id: Option<String>,
    #[serde(default)]
    pub function: Option<FunctionChunk>,
}

#[derive(Debug, Deserialize)]
pub struct FunctionChunk {
    #[serde(default)]
    pub name: Option<String>,
    #[serde(default)]
    pub arguments: Option<String>,
}

/// 流式过程中推给调用方的事件。
#[derive(Debug, Clone)]
pub enum StreamEvent {
    /// 思考增量。
    Reasoning(String),
    /// 正文增量。
    Content(String),
    /// 结束原因。
    Finish(String),
    /// token 用量。
    Usage(Usage),
}

// ============================== 回合累积 ==============================

/// 正在拼接的工具调用。
#[derive(Debug, Default, Clone)]
struct PartialCall {
    id: Option<String>,
    name: Option<String>,
    arguments: String,
}

/// 一次模型调用的完整结果。
#[derive(Debug, Default)]
pub struct AssistantTurn {
    content: String,
    reasoning: String,
    calls: BTreeMap<u32, PartialCall>,
    pub finish_reason: Option<String>,
    pub usage: Option<Usage>,
}

impl AssistantTurn {
    pub fn new() -> Self {
        Self::default()
    }

    /// 吸收一帧。
    pub fn absorb(&mut self, chunk: &Chunk) {
        for choice in &chunk.choices {
            if let Some(reasoning) = choice.delta.reasoning_content.as_ref() {
                self.reasoning.push_str(reasoning);
            }

            if let Some(content) = choice.delta.content.as_ref() {
                self.content.push_str(content);
            }

            for call in &choice.delta.tool_calls {
                let slot = self.calls.entry(call.index).or_default();

                if let Some(id) = call.id.as_ref() {
                    slot.id = Some(id.clone());
                }

                if let Some(function) = call.function.as_ref() {
                    if let Some(name) = function.name.as_ref() {
                        slot.name = Some(name.clone());
                    }

                    if let Some(arguments) = function.arguments.as_ref() {
                        slot.arguments.push_str(arguments);
                    }
                }
            }

            if let Some(reason) = choice.finish_reason.as_ref() {
                self.finish_reason = Some(reason.clone());
            }
        }

        if let Some(usage) = chunk.usage.as_ref() {
            self.usage = Some(usage.clone());
        }
    }

    pub fn content(&self) -> &str {
        &self.content
    }

    pub fn reasoning(&self) -> &str {
        &self.reasoning
    }

    /// 是否请求了工具调用。
    pub fn wants_tools(&self) -> bool {
        !self.calls.is_empty()
    }

    /// 把拼接好的工具调用定稿，按 index 升序。
    ///
    /// 缺少函数名视为协议异常——没有名字就无法分派执行。
    pub fn tool_calls(&self) -> Result<Vec<ToolCall>, String> {
        let mut calls = Vec::with_capacity(self.calls.len());

        for (index, partial) in &self.calls {
            let Some(name) = partial.name.as_ref() else {
                return Err(format!("第 {index} 个工具调用缺少函数名"));
            };

            calls.push(ToolCall {
                id: partial.id.clone().unwrap_or_else(|| format!("call_{index}")),
                kind: "function".to_string(),
                function: harness_api::FunctionCall {
                    name: name.clone(),
                    arguments: partial.arguments.clone(),
                },
            });
        }

        Ok(calls)
    }
}

// ============================== 发送 ==============================

/// 构造 HTTP 客户端。
///
/// 用**帧间空闲超时**而不是整体超时：思考模式下的长回答不该被掐断。
pub fn build_client() -> Result<reqwest::Client, String> {
    reqwest::Client::builder()
        .read_timeout(Duration::from_secs(300))
        .connect_timeout(Duration::from_secs(15))
        .build()
        .map_err(|err| format!("构造 HTTP 客户端失败：{err}"))
}

/// 发一次流式请求。
///
/// 每收到一段增量就通过 `on_event` 回调交给调用方（打印、统计自行决定），
/// 返回累积好的完整回合。
pub async fn stream_chat<F>(
    client: &reqwest::Client,
    request: ChatRequest,
    api_key: &str,
    mut on_event: F,
) -> Result<AssistantTurn, String>
where
    F: FnMut(StreamEvent),
{
    let endpoint = format!("{BASE_URL}{CHAT_PATH}");

    let response = client
        .post(&endpoint)
        .bearer_auth(api_key)
        .json(&request)
        .send()
        .await
        .map_err(|err| format!("请求发送失败：{err}"))?;

    let status = response.status();
    if !status.is_success() {
        let body = response.text().await.unwrap_or_default();
        return Err(format!("HTTP {status}：{}", body.trim()));
    }

    let mut stream = response.bytes_stream();
    let mut buffer = String::new();
    let mut turn = AssistantTurn::new();

    while let Some(item) = stream.next().await {
        let bytes = item.map_err(|err| format!("读取流失败：{err}"))?;
        buffer.push_str(&String::from_utf8_lossy(&bytes));

        // 按行切分：官方 SSE 的每条 `data:` 行都是一个完整 JSON
        while let Some(newline) = buffer.find('\n') {
            let line = buffer[..newline].trim_end_matches('\r').to_string();
            buffer.drain(..=newline);

            // 空行与注释行（服务端保活会发 `: keep-alive`）直接跳过
            if line.is_empty() || line.starts_with(':') {
                continue;
            }

            let Some(data) = line.strip_prefix("data:") else {
                continue;
            };
            let data = data.trim();

            if data == "[DONE]" {
                continue;
            }

            let chunk: Chunk = match serde_json::from_str(data) {
                Ok(chunk) => chunk,
                Err(err) => return Err(format!("无法解析响应帧：{err}\n原始内容：{data}")),
            };

            for choice in &chunk.choices {
                if let Some(reasoning) = choice.delta.reasoning_content.as_ref()
                    && !reasoning.is_empty()
                {
                    on_event(StreamEvent::Reasoning(reasoning.clone()));
                }

                if let Some(content) = choice.delta.content.as_ref()
                    && !content.is_empty()
                {
                    on_event(StreamEvent::Content(content.clone()));
                }

                if let Some(reason) = choice.finish_reason.as_ref() {
                    on_event(StreamEvent::Finish(reason.clone()));
                }
            }

            if let Some(usage) = chunk.usage.as_ref() {
                on_event(StreamEvent::Usage(usage.clone()));
            }

            turn.absorb(&chunk);
        }
    }

    Ok(turn)
}
