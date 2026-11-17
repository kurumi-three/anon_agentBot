//! 方言：同一套 OpenAI 兼容协议下，各家服务商的差异钩子。
//!
//! 协议族（请求 JSON 形状、响应解析）在 [`super::wire`] 与 [`decode_openai`] 里**只写一份**；
//! 本模块只回答三件事：
//!
//! 1. 请求路径（多数 `/chat/completions`，llama.cpp 是 `/v1/chat/completions`）；
//! 2. 鉴权头（多数 Bearer，本地服务无鉴权）；
//! 3. 请求体的方言附加字段（DeepSeek 的 `thinking` / `reasoning_effort`、
//!    llama.cpp 的 `chat_template_kwargs`）。
//!
//! [`Dialect`] 是**无状态**的：实例做成静态，per-model 的参数（如思考开关）通过
//! [`ChatOptions`] 传进钩子 —— 否则同一个方言的静态实例没法同时服务两个不同配置的模型。

use serde_json::{Map, Value};

use crate::agent::Usage;
use crate::context::message::ToolCall;
use crate::model::Reply;

use super::transport::Transport;
use super::wire::{ChatResponse, WireUsage};

/// 一次装配的通用选项：方言自己决定怎么用。
///
/// `reasoning` 对 DeepSeek 映射成 `thinking.type` + `reasoning_effort`，对 llama.cpp 映射成
/// `chat_template_kwargs.enable_thinking`（那边只有开关，没有强度）；不认识它的方言直接忽略。
/// `max_tokens` 是请求的输出上限，`None` 表示交给服务端默认。
#[derive(Debug, Clone, Copy, Default)]
pub struct ChatOptions {
    /// 推理档位。
    pub reasoning: Reasoning,
    /// 输出上限（token）；`None` 走服务端默认。
    pub max_tokens: Option<u32>,
}

/// 推理档位：取值与 DeepSeek 的 `reasoning_effort` 对齐。
///
/// 缺省 [`High`](Self::High)：既对齐 DeepSeek 服务端自己的默认值，也让"配置没写"
/// 与"服务端默认"这两件事不必靠猜。思考模式关掉就是 [`Off`](Self::Off)。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Reasoning {
    /// 关掉思考模式。
    Off,
    /// 低强度。
    Low,
    /// 高强度（默认）。
    #[default]
    High,
    /// 最高强度。
    Max,
}

impl Reasoning {
    /// 配置值 → 档位；大小写不敏感，额外认几个别名（`true` / `false`、`minimal` / `ultra` 等）。
    ///
    /// 别名只在这儿放宽：发出去的值永远是 [`Self::effort`] 的 `low` / `high` / `max`，
    /// 各家服务端看到的形状是固定的。
    pub fn parse(text: &str) -> Option<Self> {
        match text.trim().to_ascii_lowercase().as_str() {
            "off" | "none" | "disabled" | "false" | "0" => Some(Self::Off),
            "low" | "minimal" => Some(Self::Low),
            "high" | "medium" | "xhigh" | "true" | "1" => Some(Self::High),
            "max" | "ultra" => Some(Self::Max),
            _ => None,
        }
    }

    /// 是否打开思考模式；llama.cpp 这类只有开关的后端看它。
    pub const fn enabled(self) -> bool {
        !matches!(self, Self::Off)
    }

    /// 请求里的强度值；[`Off`](Self::Off) 没有强度（思考已关）。
    pub const fn effort(self) -> Option<&'static str> {
        match self {
            Self::Off => None,
            Self::Low => Some("low"),
            Self::High => Some("high"),
            Self::Max => Some("max"),
        }
    }

    /// 档位名（与配置值同形，日志与状态文字用它）。
    pub const fn name(self) -> &'static str {
        match self {
            Self::Off => "off",
            Self::Low => "low",
            Self::High => "high",
            Self::Max => "max",
        }
    }
}

/// 配置里既可以写档位名，也可以写旧的开关（`true` = 高强度、`false` = 关闭）。
impl<'de> serde::Deserialize<'de> for Reasoning {
    fn deserialize<D: serde::Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        #[derive(serde::Deserialize)]
        #[serde(untagged)]
        enum Raw {
            Text(String),
            Flag(bool),
        }

        match Raw::deserialize(deserializer)? {
            Raw::Text(text) => Self::parse(&text).ok_or_else(|| {
                serde::de::Error::custom(format!(
                    "推理档位只认 off / low / high / max（收到 {text:?}）"
                ))
            }),
            Raw::Flag(true) => Ok(Self::High),
            Raw::Flag(false) => Ok(Self::Off),
        }
    }
}

/// 方言钩子。
///
/// 所有方法都有默认实现：默认就是「标准 OpenAI 兼容服务」的行为。
/// 有差异的服务商只覆盖它真正不同的那一个方法。
pub trait Dialect: Send + Sync {
    /// 请求路径，拼在 endpoint 后面。
    fn path(&self) -> &'static str {
        "/chat/completions"
    }

    /// 鉴权头；空 key 返回空表（本地服务无鉴权）。
    fn auth_headers(&self, api_key: &str) -> Vec<(&'static str, String)> {
        if api_key.trim().is_empty() {
            return Vec::new();
        }

        vec![("Authorization", format!("Bearer {api_key}"))]
    }

    /// 请求体的方言附加字段。
    fn extend_request(&self, _body: &mut Map<String, Value>, _options: &ChatOptions) {}

    /// 响应体 → canonical 回复；默认按 OpenAI 兼容形状解析。
    fn decode(&self, body: &str, backend: &str) -> Result<Reply, String> {
        decode_openai(body, backend)
    }

    /// 是否真的会调用后端（降级件才返回 `false`）。
    fn is_live(&self) -> bool {
        true
    }

    /// 端点是否就绪。
    ///
    /// 远端服务默认 `true`（配了就当可用）；本地托管后端必须覆盖它去探 `/health` ——
    /// 「配置好了但服务没起来」不能报成就绪。
    fn healthy(&self, _transport: &Transport, _endpoint: &str) -> bool {
        true
    }

    /// 请求带 `tools` 时是否回传历史轮次的 `reasoning_content`。
    ///
    /// DeepSeek 的思考模式有硬规则：请求带工具时**必须**回传（否则 400），
    /// 不带工具时可以忽略。默认 `false` —— 只有确认接受该字段的服务商才打开。
    fn echo_reasoning(&self) -> bool {
        false
    }
}

/// 标准 OpenAI 兼容方言：没有额外字段，行为全用默认实现。
pub struct OpenAi;

impl Dialect for OpenAi {}

/// OpenAI 兼容响应体 → canonical 回复。
///
/// `backend` 只用于错误文案（让人知道是哪一家回的空），不参与解析。
pub fn decode_openai(body: &str, backend: &str) -> Result<Reply, String> {
    let response: ChatResponse = serde_json::from_str(body)
        .map_err(|error| format!("「{backend}」响应解析失败：{error}"))?;

    let Some(choice) = response.choices.into_iter().next() else {
        return Err(format!("「{backend}」响应里没有 choices"));
    };

    let content = choice.message.content.unwrap_or_default();
    let reasoning = choice
        .message
        .reasoning_content
        .filter(|value| !value.trim().is_empty());

    // 工具调用原样保留：`arguments` 是模型给的 JSON 文本，不在这里解析
    let tool_calls = choice
        .message
        .tool_calls
        .unwrap_or_default()
        .into_iter()
        .map(|call| ToolCall::new(call.id, call.function.name, call.function.arguments))
        .collect::<Vec<_>>();

    let finish_reason = choice.finish_reason;

    // 只请求工具的回合正文为空是合法的；除此之外的空正文要分开说原因
    // （截断 / 过滤 / 真的空了），混成一句会让人往错的方向查。
    if content.trim().is_empty() && reasoning.is_none() && tool_calls.is_empty() {
        return Err(empty_reply_reason(&finish_reason, backend));
    }

    Ok(Reply {
        text: content,
        reasoning,
        tool_calls,
        usage: response.usage.map(into_usage),
        finish_reason,
    })
}

/// 空正文的可读原因：把"后端没给出调用但有 tool_calls 结束原因"与"真的空了"分开。
///
/// 只回答"为什么没有可用正文"，不替调用方下结论 ——
/// `finish_reason` 的语义归调用方解释（见 `agent::conclusion_of`）。
pub(crate) fn empty_reply_reason(finish_reason: &Option<String>, backend: &str) -> String {
    match finish_reason.as_deref() {
        Some("tool_calls") => {
            "结束原因是 tool_calls，但响应里没有任何 tool_calls（后端异常）".to_string()
        }
        other => format!(
            "「{backend}」返回了空内容（finish_reason={}）",
            other.unwrap_or("<未给出>")
        ),
    }
}

/// wire 用量 → 契约层用量（字段一一对应，不做换算）。
pub(crate) fn into_usage(wire: WireUsage) -> Usage {
    Usage::new(
        wire.prompt_tokens,
        wire.completion_tokens,
        wire.total_tokens,
    )
}
