//! 方言：同一套 OpenAI 兼容协议下，各家服务商的差异钩子。
//!
//! 协议族（请求 JSON 形状、响应解析）在 [`super::wire`] 与 [`decode_openai`] 里**只写一份**；
//! 本模块只回答三件事：
//!
//! 1. 请求路径（多数 `/chat/completions`，llama.cpp 是 `/v1/chat/completions`）；
//! 2. 鉴权头（多数 Bearer，本地服务无鉴权）；
//! 3. 请求体的方言附加字段（DeepSeek 的 `thinking`、llama.cpp 的 `chat_template_kwargs`）。
//!
//! [`Dialect`] 是**无状态**的：实例做成静态，per-model 的参数（如思考开关）通过
//! [`ChatOptions`] 传进钩子 —— 否则同一个方言的静态实例没法同时服务两个不同配置的模型。

use serde_json::{Map, Value};

use harness_api::agent::Usage;
use harness_api::model::Reply;

use super::transport::Transport;
use super::wire::{ChatResponse, WireUsage};

/// 一次装配的通用选项：方言自己决定怎么用。
///
/// `thinking` 对 DeepSeek 映射成 `thinking.type`，对 llama.cpp 映射成
/// `chat_template_kwargs.enable_thinking`；不认识它的方言直接忽略。
#[derive(Debug, Clone, Copy, Default)]
pub struct ChatOptions {
    /// 是否打开思考模式。
    pub thinking: bool,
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
    let finish_reason = choice.finish_reason;

    // 空正文有两类原因，必须分开说：一类是模型在请求工具，一类是真的被截断/过滤。
    // 混成一句"返回了空内容"会让人往错的方向查。
    if content.trim().is_empty() && reasoning.is_none() {
        return Err(empty_reply_reason(&finish_reason, backend));
    }

    Ok(Reply {
        text: content,
        reasoning,
        usage: response.usage.map(into_usage),
        finish_reason,
    })
}

/// 空正文的可读原因：把"模型在请求工具"与"真的空了"分开。
///
/// 只回答"为什么没有可用正文"，不替调用方下结论 ——
/// `finish_reason` 的语义归调用方解释（见 `agent::conclusion_of`）。
fn empty_reply_reason(finish_reason: &Option<String>, backend: &str) -> String {
    match finish_reason.as_deref() {
        Some("tool_calls") => {
            "模型请求了工具调用，而当前没有工具（finish_reason=tool_calls）".to_string()
        }
        other => format!(
            "「{backend}」返回了空内容（finish_reason={}）",
            other.unwrap_or("<未给出>")
        ),
    }
}

/// wire 用量 → 契约层用量（字段一一对应，不做换算）。
fn into_usage(wire: WireUsage) -> Usage {
    Usage::new(
        wire.prompt_tokens,
        wire.completion_tokens,
        wire.total_tokens,
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn default_auth_is_bearer() {
        let headers = OpenAi.auth_headers("sk-test");

        assert_eq!(headers.len(), 1);
        assert_eq!(headers[0].1, "Bearer sk-test");
    }

    #[test]
    fn a_blank_key_produces_no_header() {
        // 本地服务没有密钥：不能发一个空的 `Authorization: Bearer `
        assert!(OpenAi.auth_headers("  ").is_empty());
    }

    #[test]
    fn the_standard_dialect_adds_nothing_to_the_request() {
        let mut body = Map::new();

        OpenAi.extend_request(&mut body, &ChatOptions { thinking: true });

        assert!(body.is_empty());
    }

    #[test]
    fn a_reply_keeps_content_reasoning_and_usage() {
        let reply = OpenAi
            .decode(
                r#"{
                    "choices": [{
                        "message": { "content": "答案", "reasoning_content": "推理" },
                        "finish_reason": "stop"
                    }],
                    "usage": { "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15 }
                }"#,
                "test",
            )
            .expect("正常响应应当解析");

        assert_eq!(reply.text, "答案");
        assert_eq!(reply.reasoning.as_deref(), Some("推理"));
        assert_eq!(reply.usage, Some(Usage::new(10, 5, 15)));
        assert_eq!(reply.finish_reason.as_deref(), Some("stop"));
    }

    #[test]
    fn a_blank_body_is_explained_with_the_backend_name() {
        let error = OpenAi
            .decode(
                r#"{ "choices": [{ "message": { "content": "" }, "finish_reason": "stop" }] }"#,
                "示例后端",
            )
            .expect_err("空正文应当报错");

        // 错的是哪一家要能看出来：多后端共存时"返回了空内容"单独一句没有排查价值
        assert!(error.contains("示例后端"), "{error}");
    }
}
