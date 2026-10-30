//! DeepSeek Chat Completions 客户端（阻塞式：一次请求换一句回复）。
//!
//! 只实现最小可用面：**非流式**、不带工具。
//!
//! 两个类型，各管一件事：
//!
//! | 类型 | 职责 |
//! | --- | --- |
//! | [`DeepSeek`] | **模型**：实现 [`LlmModel`]（含 encode / decode / complete）与传输，装配后由目录持有 |
//! | [`DeepSeekProvider`] | **提供商**：按配置把它装出来 |
//!
//! DeepSeek 的 wire 形状全在本文件与 [`wire`] 里，不跨 dylib、不进契约层：
//! harness 侧永远只看到 [`Message`] 与 [`Reply`]。

mod wire;

use std::time::Duration;

use harness_api::agent::Usage;
use harness_api::context::Message;
use harness_api::model::{Fatal, LlmModel, Model, ModelRef, Reply};
use harness_api::provider::{LoadError, LoadSpec, Provider};
use serde::Deserialize;

use self::wire::{ChatRequest, ChatResponse, WireMessage, WireThinking, WireUsage};
use super::{ENV_API_KEY, ENV_API_KEY_ALIAS, read};

/// 官方端点（不含路径）。
pub const DEFAULT_ENDPOINT: &str = "https://api.deepseek.com";
/// 默认模型（官方可选值之一）。
pub const DEFAULT_MODEL: &str = "deepseek-flash";

/// 单次请求总时限：够慢模型跑完，又不至于把界面永远挂在"思考中"。
const TIMEOUT: Duration = Duration::from_secs(120);
/// 错误正文最多回显多少字符（避免把整页 HTML 灌进界面）。
const ERROR_LIMIT: usize = 300;

/// DeepSeek 模型客户端：配置 + 传输 + 这一家的消息转译。
pub struct DeepSeek {
    /// 形如 `https://api.deepseek.com`（尾部斜杠已去掉）。
    endpoint: String,
    api_key: String,
    /// 模型名（配置来的动态值，因此不能进 `name`）。
    model: String,
    /// 思考模式：打开后请求带 `thinking.type = enabled`，响应里会多出 `reasoning_content`。
    thinking: bool,
    /// 复用连接的 HTTP 客户端（每次调用仍是一问一答）。
    http: ureq::Agent,
}

impl DeepSeek {
    /// 装配客户端。
    pub fn new(
        endpoint: impl Into<String>,
        api_key: impl Into<String>,
        model: impl Into<String>,
        thinking: bool,
    ) -> Self {
        let http: ureq::Agent = ureq::Agent::config_builder()
            .timeout_global(Some(TIMEOUT))
            // 非 2xx 也要拿到响应体：错误原因在 body 里，比一个状态码有用
            .http_status_as_error(false)
            .build()
            .into();

        Self {
            endpoint: endpoint.into().trim_end_matches('/').to_string(),
            api_key: api_key.into(),
            model: model.into(),
            thinking,
            http,
        }
    }

    /// `{endpoint}/chat/completions`。
    fn url(&self) -> String {
        format!("{}/chat/completions", self.endpoint)
    }

    /// 把请求体发出去，拿回原始响应体。
    ///
    /// 只关心 HTTP：请求体长什么样是方言的事。
    fn post(&self, body: &str) -> Result<String, String> {
        let mut response = self
            .http
            .post(self.url())
            .header("Content-Type", "application/json")
            .header("Authorization", format!("Bearer {}", self.api_key))
            .send(body)
            .map_err(|error| format!("请求失败：{error}"))?;

        let status = response.status();
        let text = response
            .body_mut()
            .read_to_string()
            .map_err(|error| format!("读取响应失败：{error}"))?;

        if !status.is_success() {
            return Err(format!(
                "DeepSeek 返回 {}：{}",
                status.as_u16(),
                truncate(&text, ERROR_LIMIT)
            ));
        }

        Ok(text)
    }
}

impl Model for DeepSeek {
    fn name(&self) -> &'static str {
        "deepseek"
    }

    fn ready(&self) -> bool {
        true
    }

    /// 展示名带上模型名（它来自配置，是动态的，所以不能进 `name`）。
    fn label(&self) -> String {
        format!("deepseek:{}", self.model)
    }
}

impl LlmModel for DeepSeek {
    fn is_live(&self) -> bool {
        true
    }

    /// canonical 上下文 → DeepSeek 的请求体。
    ///
    /// 整请求级：逐条过 [`encode_message`]，而不是散在各处的字段映射。
    fn encode(&self, messages: &[Message]) -> Result<String, Fatal> {
        let mut wire = Vec::with_capacity(messages.len());

        for message in messages {
            wire.push(encode_message(message)?);
        }

        let request = ChatRequest {
            model: &self.model,
            messages: wire,
            stream: false,
            thinking: WireThinking {
                kind: if self.thinking { "enabled" } else { "disabled" },
            },
        };

        serde_json::to_string(&request)
            .map_err(|error| Fatal::build(format!("序列化失败：{error}")))
    }

    /// DeepSeek 的响应体 → canonical 回复。
    fn decode(&self, body: &str) -> Result<Reply, String> {
        let response: ChatResponse =
            serde_json::from_str(body).map_err(|error| format!("响应解析失败：{error}"))?;

        let Some(choice) = response.choices.into_iter().next() else {
            return Err("响应里没有 choices".to_string());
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
            return Err(empty_reply_reason(&finish_reason, self.thinking));
        }

        Ok(Reply {
            text: content,
            reasoning,
            usage: response.usage.map(into_usage),
            finish_reason,
        })
    }

    /// 编码 → 发送 → 解码。
    fn complete(&self, messages: &[Message]) -> Result<Reply, String> {
        let body = self.encode(messages).map_err(|fatal| fatal.to_string())?;
        let response = self.post(&body)?;

        self.decode(&response)
    }
}

/// 一条 canonical 消息 → 一条 DeepSeek wire 消息。
///
/// 三条规则：
///
/// 1. 只发 `role` + `content`；
/// 2. `reasoning_content` **不回传** —— 官方只在"带工具调用的助手回合"要求回传，
///    其余回合带上会报错。当前没有工具，所以一律不带。这是**编码规则**，不是丢弃；
/// 3. canonical 里有、这里编码不了的字段一律 [`Fatal::Unsupported`] 并**点名字段**。
///    静默丢弃会让一条本该 400 的请求看起来成功了。
fn encode_message(message: &Message) -> Result<WireMessage, Fatal> {
    if message.is_tool_call() {
        return Err(Fatal::unsupported(
            "tool_calls",
            "DeepSeek 客户端尚未实现工具调用，无法编码",
        ));
    }

    if message.tool_call_id.is_some() {
        return Err(Fatal::unsupported(
            "tool_call_id",
            "DeepSeek 客户端尚未实现工具调用，无法编码",
        ));
    }

    if message.name.is_some() {
        return Err(Fatal::unsupported(
            "name",
            "DeepSeek 不发送该字段；它在 canonical 层也没有任何消费者，建议从 Message 里删除",
        ));
    }

    Ok(WireMessage {
        role: message.role.as_str(),
        content: message.content.clone().unwrap_or_default(),
    })
}

/// 空正文的可读原因：把"模型在请求工具"与"真的空了"分开。
///
/// 只回答"为什么没有可用正文"，不替调用方下结论 ——
/// `finish_reason` 的语义归调用方解释（见 `agent::reason_of` / `failure_of`）。
fn empty_reply_reason(finish_reason: &Option<String>, thinking: bool) -> String {
    match finish_reason.as_deref() {
        Some("tool_calls") => {
            "模型请求了工具调用，而当前没有工具（finish_reason=tool_calls）".to_string()
        }
        other => format!(
            "模型返回了空内容（finish_reason={}，thinking={thinking}）",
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

/// 配置里 `params` 段的类型（由本提供商解释）。
#[derive(Debug, Default, Deserialize)]
#[serde(rename_all = "camelCase", default)]
pub struct DeepSeekParams {
    /// 密钥；缺省时读 [`ENV_API_KEY`] / [`ENV_API_KEY_ALIAS`]。
    ///
    /// 刻意允许留空：**密钥不必写进配置文件**（那份文件可能进版本库）。
    pub api_key: Option<String>,
    /// 模型名；缺省 [`DEFAULT_MODEL`]。
    pub model: Option<String>,
    /// 端点；缺省 [`DEFAULT_ENDPOINT`]。
    pub endpoint: Option<String>,
    /// 思考模式；缺省关闭（基础对话要的是快与省 token）。
    pub thinking: bool,
}

/// DeepSeek 的提供商：按配置（密钥回退环境变量）装出一个可调用的生成模型。
pub struct DeepSeekProvider;

impl Provider for DeepSeekProvider {
    fn kind(&self) -> &'static str {
        "deepseek"
    }

    fn load(&self, spec: &LoadSpec) -> Result<ModelRef, LoadError> {
        let params: DeepSeekParams = crate::provider::parse_params(spec)?;

        // 密钥三级：配置 → 首选环境变量 → 兼容别名。都没有就是配置错误，明确报出来
        // （不回退到降级件 —— 用户既然显式配了 deepseek 槽位，静默降级只会让人以为配好了）
        let api_key = params
            .api_key
            .filter(|key| !key.trim().is_empty())
            .or_else(|| read(ENV_API_KEY))
            .or_else(|| read(ENV_API_KEY_ALIAS));

        let Some(api_key) = api_key else {
            return Err(LoadError::Backend {
                kind: "deepseek".to_string(),
                reason: format!("未配置密钥：请在 params.apiKey 或环境变量 {ENV_API_KEY} 里提供"),
            });
        };

        let model = DeepSeek::new(
            params
                .endpoint
                .unwrap_or_else(|| DEFAULT_ENDPOINT.to_string()),
            api_key,
            params.model.unwrap_or_else(|| DEFAULT_MODEL.to_string()),
            params.thinking,
        );

        // 进程期模型：与目录只存 `&'static` 对齐
        Ok(ModelRef::Llm(Box::leak(Box::new(model))))
    }
}

/// 截断过长文本（按字符，不切坏 UTF-8）。
fn truncate(text: &str, limit: usize) -> String {
    let trimmed = text.trim();

    if trimmed.chars().count() <= limit {
        return trimmed.to_string();
    }

    let head: String = trimmed.chars().take(limit).collect();

    format!("{head}…")
}

#[cfg(test)]
mod tests {
    use super::*;
    use harness_api::context::{Message, Role, ToolCall, assistant, system, user};
    use serde_json::{Value, json};

    fn spec(params: serde_json::Value) -> LoadSpec {
        LoadSpec {
            dir: None,
            params: if params.is_null() {
                String::new()
            } else {
                params.to_string()
            },
        }
    }

    /// 转译测试用的客户端：不联网、不发请求，只看 encode / decode 两个纯函数。
    fn model(thinking: bool) -> DeepSeek {
        DeepSeek::new(
            "https://example.invalid",
            "sk-test",
            "deepseek-flash",
            thinking,
        )
    }

    /// 编码成 JSON 值，便于按形状比对（比逐字比对字符串稳）。
    fn request(model: &DeepSeek, messages: &[Message]) -> Value {
        let body = model.encode(messages).expect("这些消息应当能编码");
        serde_json::from_str(&body).expect("编码结果应当是 JSON")
    }

    #[test]
    fn a_user_message_encodes_to_the_official_shape() {
        let encoded = request(&model(false), &[user("你好")]);

        assert_eq!(
            encoded,
            json!({
                "model": "deepseek-flash",
                "messages": [{ "role": "user", "content": "你好" }],
                "stream": false,
                "thinking": { "type": "disabled" }
            })
        );
    }

    #[test]
    fn thinking_mode_is_switched_on_in_the_request() {
        let encoded = request(&model(true), &[user("你好")]);
        assert_eq!(encoded["thinking"]["type"], "enabled");
    }

    #[test]
    fn several_messages_keep_their_order_and_roles() {
        let encoded = request(
            &model(false),
            &[system("你是助手"), user("第一句"), assistant("第二句")],
        );

        let roles: Vec<&str> = encoded["messages"]
            .as_array()
            .expect("messages 应当是数组")
            .iter()
            .map(|message| message["role"].as_str().expect("role 应当是字符串"))
            .collect();

        assert_eq!(roles, ["system", "user", "assistant"]);
    }

    #[test]
    fn reasoning_content_is_not_echoed_back() {
        // 官方只在"带工具调用的助手回合"要求回传推理内容；
        // 当前没有工具，所以一律不带 —— 这是编码规则，不是丢失。
        let mut message = assistant("答案");
        message.reasoning_content = Some("推理过程".to_string());

        let encoded = request(&model(true), &[message]);

        assert_eq!(
            encoded["messages"][0],
            json!({ "role": "assistant", "content": "答案" })
        );
    }

    #[test]
    fn an_unknown_field_is_refused_instead_of_silently_dropped() {
        let mut message = user("你好");
        message.name = Some("甲".to_string());

        let error = model(false)
            .encode(&[message])
            .expect_err("带 name 应当被拒绝，而不是悄悄丢掉");

        // 拒绝是结构性的：故障里带着字段名，而不是一句需要人去读的文案
        assert_eq!(error.field(), Some("name"));
        assert!(
            matches!(&error, Fatal::Unsupported { field: "name", .. }),
            "{error}"
        );
    }

    #[test]
    fn tool_calls_are_refused_until_the_client_implements_them() {
        let message =
            Message::assistant_tool_calls(vec![ToolCall::new("call_1", "read_file", "{}")]);

        let error = model(false)
            .encode(&[message])
            .expect_err("带 tool_calls 应当被拒绝");

        assert_eq!(error.field(), Some("tool_calls"));
    }

    #[test]
    fn a_tool_result_is_refused_until_the_client_implements_them() {
        let error = model(false)
            .encode(&[Message::tool("call_1", "结果")])
            .expect_err("带 tool_call_id 应当被拒绝");

        assert_eq!(error.field(), Some("tool_call_id"));
    }

    #[test]
    fn decode_reads_content_reasoning_usage_and_finish_reason() {
        let reply = model(true)
            .decode(
                r#"{
                    "choices": [{
                        "message": { "content": "答案", "reasoning_content": "推理" },
                        "finish_reason": "stop"
                    }],
                    "usage": { "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15 }
                }"#,
            )
            .expect("正常响应应当解析");

        assert_eq!(reply.text, "答案");
        assert_eq!(reply.reasoning.as_deref(), Some("推理"));
        assert_eq!(reply.usage, Some(Usage::new(10, 5, 15)));
        assert_eq!(reply.finish_reason.as_deref(), Some("stop"));
    }

    #[test]
    fn decode_survives_a_usage_missing_an_item() {
        let reply = model(false)
            .decode(
                r#"{
                    "choices": [{ "message": { "content": "答案" }, "finish_reason": "stop" }],
                    "usage": { "prompt_tokens": 10, "completion_tokens": 5 }
                }"#,
            )
            .expect("少一个用量字段不该让整个响应失败");

        assert_eq!(reply.usage, Some(Usage::new(10, 5, 0)));
    }

    #[test]
    fn decode_says_tool_calls_when_the_model_asked_for_tools() {
        let error = model(false)
            .decode(r#"{ "choices": [{ "message": { "content": "" }, "finish_reason": "tool_calls" }] }"#)
            .expect_err("空正文应当报错");

        assert!(error.contains("工具调用"), "{error}");
    }

    #[test]
    fn decode_rejects_an_empty_choice_list() {
        let error = model(false)
            .decode(r#"{ "choices": [] }"#)
            .expect_err("没有 choices 应当报错");

        assert!(error.contains("choices"), "{error}");
    }

    #[test]
    fn a_reply_reaches_the_context_without_losing_its_parts() {
        // seam 级往返：canonical → 请求体 → 响应体 → canonical。
        // 这条测试是"canonical 能表达的东西，往返之后还在"的守卫。
        let model = model(true);

        let encoded = request(&model, &[user("问题")]);
        assert_eq!(encoded["messages"][0]["content"], "问题");

        let reply = model
            .decode(
                r#"{
                    "choices": [{
                        "message": { "content": "答案", "reasoning_content": "推理" },
                        "finish_reason": "stop"
                    }]
                }"#,
            )
            .expect("正常响应应当解析");
        let message = Message::from(reply);

        assert_eq!(message.role, Role::Assistant);
        assert_eq!(message.content.as_deref(), Some("答案"));
        assert_eq!(message.reasoning_content.as_deref(), Some("推理"));
    }

    #[test]
    fn params_default_to_the_official_endpoint_and_model() {
        let params: DeepSeekParams = crate::provider::parse_params(&spec(serde_json::Value::Null))
            .expect("缺省参数应当用默认值");

        assert_eq!(params.api_key, None);
        assert_eq!(params.model, None);
        assert!(!params.thinking, "思考模式默认关闭");
    }

    #[test]
    fn params_keep_what_the_config_says() {
        let params: DeepSeekParams = crate::provider::parse_params(&spec(serde_json::json!({
            "apiKey": "sk-test",
            "model": "deepseek-reasoner",
            "endpoint": "https://example.invalid",
            "thinking": true
        })))
        .expect("完整参数应当能解析");

        assert_eq!(params.api_key.as_deref(), Some("sk-test"));
        assert_eq!(params.model.as_deref(), Some("deepseek-reasoner"));
        assert_eq!(params.endpoint.as_deref(), Some("https://example.invalid"));
        assert!(params.thinking);
    }

    #[test]
    fn a_key_in_the_config_is_enough_to_load() {
        let loaded = DeepSeekProvider
            .load(&spec(serde_json::json!({ "apiKey": "sk-test" })))
            .expect("配了密钥就应当装得出来");

        assert_eq!(loaded.capability(), "llm");
        assert_eq!(loaded.model().name(), "deepseek");
        // 展示名带模型名（动态），身份名保持静态
        assert_eq!(loaded.model().label(), "deepseek:deepseek-flash");
    }

    #[test]
    fn missing_key_is_reported_instead_of_falling_back_to_echo() {
        // 前置条件：开发机上可能真的配了密钥，那就跳过 —— 测试不该因为环境而红
        if read(ENV_API_KEY).is_some() || read(ENV_API_KEY_ALIAS).is_some() {
            return;
        }

        let error = DeepSeekProvider
            .load(&spec(serde_json::Value::Null))
            .expect_err("没有密钥应当报错，而不是静默降级");

        assert!(
            matches!(&error, LoadError::Backend { kind, reason }
                if kind == "deepseek" && reason.contains(ENV_API_KEY)),
            "错误原因应当点明去哪儿配密钥：{error}"
        );
    }
}
