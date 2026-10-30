//! DeepSeek 方言：与标准 OpenAI 兼容协议相比，只多一个 `thinking` 字段。
//!
//! 客户端本体（传输、协议、编解码）在 [`crate::chat`]，本模块只放
//! **这一家的差异**：
//!
//! | 差异 | 落点 |
//! | --- | --- |
//! | 请求体的 `thinking.type` | [`DeepSeekDialect::extend_request`] |
//! | 响应里的 `reasoning_content` | 协议层已覆盖（OpenAI 兼容形状） |
//! | 空正文的原因解释 | 协议层已覆盖（按 `finish_reason` 分开说） |
//!
//! 预设（端点 / 默认模型 / 密钥环境变量）在 [`crate::chat::presets`]。
//!
//! 放在契约层而不是宿主：插件如果想加一家"像 DeepSeek 一样多一个字段"的服务商，
//! 照着本模块写一个 `Dialect` 即可，不必自己重实现传输与协议。

use serde_json::{Map, Value, json};

use crate::chat::{ChatOptions, Dialect};

/// 官方端点（不含路径）。
pub const DEFAULT_ENDPOINT: &str = "https://api.deepseek.com";
/// 默认模型（官方可选值之一）。
pub const DEFAULT_MODEL: &str = "deepseek-flash";
/// 密钥（首选）。
pub const ENV_API_KEY: &str = "DEEPSEEK_API_KEY";
/// 密钥（兼容别名）。
pub const ENV_API_KEY_ALIAS: &str = "HARNESS_API_KEY";

/// DeepSeek 的方言。
pub struct DeepSeekDialect;

impl Dialect for DeepSeekDialect {
    /// 思考模式开关：打开后请求带 `thinking.type = enabled`，响应里会多出 `reasoning_content`。
    fn extend_request(&self, body: &mut Map<String, Value>, options: &ChatOptions) {
        let kind = if options.thinking {
            "enabled"
        } else {
            "disabled"
        };

        body.insert("thinking".to_string(), json!({ "type": kind }));
    }
}

/// 方言实例：预设表与测试都引用它。
pub static DIALECT: DeepSeekDialect = DeepSeekDialect;

#[cfg(test)]
mod tests {
    use crate::chat::{Chat, ChatOptions, ChatParams, ChatSpec, REMOTE_TIMEOUT, parse_chat_params};
    use crate::context::{Message, Role, ToolCall, assistant, system, user};
    use crate::model::LlmModel;
    use crate::provider::LoadSpec;
    use serde_json::{Value, json};

    /// 转译测试用的客户端：不联网、不发请求，只看 encode / decode 两个纯函数。
    fn model(thinking: bool) -> Chat {
        Chat::new(ChatSpec {
            kind: "deepseek",
            dialect: &super::DIALECT,
            endpoint: "https://example.invalid".to_string(),
            api_key: "sk-test".to_string(),
            model: "deepseek-flash".to_string(),
            options: ChatOptions { thinking },
            timeout: REMOTE_TIMEOUT,
        })
    }

    /// 编码成 JSON 值，便于按形状比对（比逐字比对字符串稳）。
    fn request(model: &Chat, messages: &[Message]) -> Value {
        let body = model.encode(messages).expect("这些消息应当能编码");

        serde_json::from_str(&body).expect("编码结果应当是 JSON")
    }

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
        assert_eq!(reply.usage, Some(crate::agent::Usage::new(10, 5, 15)));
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

        assert_eq!(reply.usage, Some(crate::agent::Usage::new(10, 5, 0)));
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
        let params: ChatParams =
            parse_chat_params(&spec(serde_json::Value::Null)).expect("缺省参数应当用默认值");

        assert_eq!(params.api_key, None);
        assert_eq!(params.model, None);
        assert!(!params.thinking, "思考模式默认关闭");
    }

    #[test]
    fn params_keep_what_the_config_says() {
        let params: ChatParams = parse_chat_params(&spec(serde_json::json!({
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
}
