//! 通用文本后端基座：实现 [`LlmModel`] 的骨架，服务商只填方言。
//!
//! # 为什么有这一层
//!
//! 接第二个服务商时，`DeepSeek` 文件里的四件事会被整份复制：HTTP 传输、鉴权、
//! OpenAI 兼容编解码、服务商方言。前三个与服务商无关，第四个才是差异。
//! 本模块把前三件抽成一份，把第四件交给 [`Dialect`]。
//!
//! # 为什么在契约层（`harness-api`）
//!
//! **插件也要能复用基座**：插件实现自己的后端时，若不依赖本模块，就得把传输与协议解析
//! 再抄一遍；而 `harness-core` 是 bin crate，插件根本依赖不到。
//! 所以基座与预设放在 api crate —— 插件依赖一个 crate 就能写出兼容后端，
//! 这与「契约层只放跨 dylib 类型」的旧纪律相比多了一条：**可复用的实现也属于插件开发 API**。
//! 代价是 api crate 引入 `serde` / `ureq`（见 `Cargo.toml` 的说明）。
//!
//! ```text
//! complete(messages) = encode(messages) → transport.post_json(url) → dialect.decode(body)
//! ```
//!
//! 这条骨架是**唯一**的：实现者不重写调用顺序，只改 [`Dialect`] 的钩子。
//!
//! # 与契约层的分工
//!
//! [`LlmModel`] 是契约（跨 dylib），本类型是**实现**（只在 core 内可见）。
//! 因此 [`Dialect`] 不是 ABI 的一部分 —— 加一个钩子不需要升 `ABI_VERSION`。
//!
//! # 端点可变
//!
//! 远端后端的端点装配期就定了；托管本地后端（llama.cpp）要等子进程起来才知道端口。
//! 所以端点放在 [`OnceLock`] 里：装配期能定就定，托管模式由 `prewarm` 回填。
//! 两种形态共用一个类型，`complete` 在端点未就绪时明确报错，而不是连一个空地址。

pub mod deepseek;
pub mod dialect;
pub mod presets;
mod transport;
mod wire;

use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

use serde::Deserialize;

use crate::context::Message;
use crate::model::{Fatal, LlmModel, Model, Reply};
use crate::provider::{LoadError, LoadSpec};

pub use self::dialect::{ChatOptions, Dialect, OpenAi};
pub use self::presets::{PRESETS, Preset};

pub use self::transport::Transport;

use self::wire::{ChatRequest, WireMessage};

/// 远端后端的一次请求时限：够慢模型跑完，又不至于把界面永远挂在"思考中"。
pub const REMOTE_TIMEOUT: Duration = Duration::from_secs(120);

/// 探活结论的缓存时长。
///
/// `ready()` 会被界面按帧读取，不能每次都打一次 HTTP；2 s 足够让「服务刚挂掉」
/// 在界面上可见，又不会把探活变成压力。
const HEALTH_TTL: Duration = Duration::from_secs(2);

/// 装配一个通用文本后端所需的全部输入。
///
/// 单独成结构体而不是塞进 `new` 的参数列表：字段会随形态增加（端点、超时、托管参数），
/// 参数列表每加一项都动所有调用点。
pub struct ChatSpec {
    /// 身份名（`Model::name`）：预设的 kind，如 `"deepseek"`。
    pub kind: &'static str,
    /// 这一家的方言。
    pub dialect: &'static dyn Dialect,
    /// 端点；空串表示"尚未确定"（托管后端等 `prewarm` 回填）。
    pub endpoint: String,
    /// 密钥；本地无鉴权后端为空串。
    pub api_key: String,
    /// 模型名（配置来的动态值，因此不进 `name`）。
    pub model: String,
    /// 通用选项（思考开关等）。
    pub options: ChatOptions,
    /// 一次请求的时限。
    pub timeout: Duration,
}

/// 通用文本后端：协议 + 传输 + 方言组合出的一个 [`LlmModel`]。
pub struct Chat {
    kind: &'static str,
    dialect: &'static dyn Dialect,
    /// 端点；托管后端由 `prewarm` 在子进程就绪后回填。
    endpoint: OnceLock<String>,
    api_key: String,
    model: String,
    options: ChatOptions,
    transport: Transport,
    /// 探活缓存：`(采样时刻, 结论)`。
    health: Mutex<Option<(Instant, bool)>>,
}

impl Chat {
    /// 按 spec 装配。
    ///
    /// `spec.endpoint` 为空时组装出一个**端点未就绪**的实例（托管形态），
    /// 由之后调 [`Chat::set_endpoint`] 回填。
    pub fn new(spec: ChatSpec) -> Self {
        let transport = Transport::new(spec.timeout);
        let kind = spec.kind;
        let dialect = spec.dialect;
        let api_key = spec.api_key;
        let model = spec.model;
        let options = spec.options;

        let chat = Self {
            kind,
            dialect,
            endpoint: OnceLock::new(),
            api_key,
            model,
            options,
            transport,
            health: Mutex::new(None),
        };

        if !spec.endpoint.is_empty() {
            let _ = chat.endpoint.set(spec.endpoint);
        }

        chat
    }

    /// 回填端点；已经定过则返回 `false`（第二个提供者不能悄悄改掉端点）。
    pub fn set_endpoint(&self, endpoint: String) -> bool {
        !endpoint.is_empty() && self.endpoint.set(endpoint).is_ok()
    }

    /// 当前端点（未就绪时为 `None`）。
    pub fn endpoint(&self) -> Option<&str> {
        self.endpoint.get().map(String::as_str)
    }

    /// 模型名（配置来的动态值）。
    pub fn model(&self) -> &str {
        &self.model
    }

    /// 端点是否就绪；带缓存，避免界面按帧读取时反复探活。
    fn probe(&self) -> bool {
        let Some(endpoint) = self.endpoint() else {
            return false;
        };

        let now = Instant::now();
        {
            let cached = self.health.lock().unwrap();

            if let Some((at, value)) = *cached
                && now.duration_since(at) < HEALTH_TTL
            {
                return value;
            }
        }

        let value = self.dialect.healthy(&self.transport, endpoint);
        *self.health.lock().unwrap() = Some((now, value));

        value
    }
}

impl Model for Chat {
    fn name(&self) -> &'static str {
        self.kind
    }

    fn ready(&self) -> bool {
        self.probe()
    }

    /// 预热：把探活结论先填进缓存，让首个请求不必等探活。
    fn prewarm(&self) {
        self.probe();
    }

    /// 展示名带上模型名（它来自配置，是动态的，所以不能进 `name`）。
    fn label(&self) -> String {
        format!("{}:{}", self.kind, self.model)
    }
}

impl LlmModel for Chat {
    fn is_live(&self) -> bool {
        self.dialect.is_live()
    }

    /// canonical 上下文 → OpenAI 兼容请求体（含方言附加字段）。
    ///
    /// 整请求级：逐条过 [`encode_message`]，而不是散在各处的字段映射。
    fn encode(&self, messages: &[Message]) -> Result<String, Fatal> {
        let mut extra = serde_json::Map::new();
        self.dialect.extend_request(&mut extra, &self.options);

        let mut wire = Vec::with_capacity(messages.len());
        for message in messages {
            wire.push(encode_message(message)?);
        }

        let request = ChatRequest {
            model: &self.model,
            messages: wire,
            stream: false,
            extra,
        };

        serde_json::to_string(&request)
            .map_err(|error| Fatal::build(format!("序列化失败：{error}")))
    }

    fn decode(&self, body: &str) -> Result<Reply, String> {
        self.dialect.decode(body, self.kind)
    }

    /// 编码 → 发送 → 解码。
    ///
    /// 端点未就绪（托管后端尚未拉起）时明确报出来，而不是连一个空地址。
    fn complete(&self, messages: &[Message]) -> Result<Reply, String> {
        let Some(endpoint) = self.endpoint() else {
            return Err("本地模型端点尚未就绪（等待服务启动）".to_string());
        };

        let body = self.encode(messages).map_err(|fatal| fatal.to_string())?;
        let headers = self.dialect.auth_headers(&self.api_key);
        let url = format!("{endpoint}{}", self.dialect.path());
        let response = self.transport.post_json(&url, &headers, &body)?;

        self.decode(&response)
    }
}

/// 一条 canonical 消息 → 一条 wire 消息。
///
/// 三条规则：
///
/// 1. 只发 `role` + `content`；
/// 2. `reasoning_content` **不回传** —— 各家只在"带工具调用的助手回合"要求回传，
///    其余回合带上会报错。当前没有工具，所以一律不带。这是**编码规则**，不是丢弃；
/// 3. canonical 里有、这里编码不了的字段一律 [`Fatal::Unsupported`] 并**点名字段**。
///    静默丢弃会让一条本该 400 的请求看起来成功了。
fn encode_message(message: &Message) -> Result<WireMessage, Fatal> {
    if message.is_tool_call() {
        return Err(Fatal::unsupported(
            "tool_calls",
            "文本后端尚未实现工具调用，无法编码",
        ));
    }

    if message.tool_call_id.is_some() {
        return Err(Fatal::unsupported(
            "tool_call_id",
            "文本后端尚未实现工具调用，无法编码",
        ));
    }

    if message.name.is_some() {
        return Err(Fatal::unsupported(
            "name",
            "OpenAI 兼容协议不发送该字段；它在 canonical 层也没有任何消费者，建议从 Message 里删除",
        ));
    }

    Ok(WireMessage {
        role: message.role.as_str(),
        content: message.content.clone().unwrap_or_default(),
    })
}

/// 预设参数的通用形状：所有 OpenAI 兼容服务商共用。
///
/// 刻意允许 `api_key` 留空：**密钥不必写进配置文件**（那份文件可能进版本库），
/// 由预设的 `env_keys` 兜底。
#[derive(Debug, Default, Deserialize)]
#[serde(rename_all = "camelCase", default)]
pub struct ChatParams {
    /// 密钥；缺省时读预设的环境变量。
    pub api_key: Option<String>,
    /// 模型名；缺省用预设的默认值。
    pub model: Option<String>,
    /// 端点；缺省用预设的默认值。
    pub endpoint: Option<String>,
    /// 思考模式；缺省关闭（基础对话要的是快与省 token）。
    pub thinking: bool,
}

/// 解析 `LoadSpec.params` 成通用 chat 参数；没写参数视为全用默认值。
///
/// 放在本模块而不是宿主：预设装载就在本 crate 内完成，
/// 不该让"一个 crate 装出来"这件事反过来依赖 `harness-core`。
pub(crate) fn parse_chat_params(spec: &LoadSpec) -> Result<ChatParams, LoadError> {
    if !spec.has_params() {
        return Ok(ChatParams::default());
    }

    serde_json::from_str(&spec.params).map_err(|error| LoadError::Params {
        reason: error.to_string(),
    })
}

/// 读一个环境变量；空白视作未设置。
///
/// 公开给宿主：预设表与宿主的环境变量回退（`from_env`）用同一套判空规则，
/// 两处各写一份必然漂移（一处把空白当已设置，另一处不算）。
pub fn read_env(name: &str) -> Option<String> {
    let value = std::env::var(name).ok()?.trim().to_string();

    if value.is_empty() { None } else { Some(value) }
}

#[cfg(test)]
mod tests {
    use crate::context::{ToolCall, assistant, user};
    use crate::model::Model;
    use serde_json::Value;

    use super::dialect::OpenAi;
    use super::*;

    fn chat(thinking: bool) -> Chat {
        Chat::new(ChatSpec {
            kind: "test",
            dialect: &OpenAi,
            endpoint: "https://example.invalid".to_string(),
            api_key: "sk-test".to_string(),
            model: "test-model".to_string(),
            options: ChatOptions { thinking },
            timeout: REMOTE_TIMEOUT,
        })
    }

    fn request(model: &Chat, messages: &[Message]) -> Value {
        let body = model.encode(messages).expect("这些消息应当能编码");

        serde_json::from_str(&body).expect("编码结果应当是 JSON")
    }

    #[test]
    fn identity_comes_from_the_spec_and_label_carries_the_model() {
        let model = chat(false);

        assert_eq!(model.name(), "test");
        assert_eq!(model.label(), "test:test-model");
        assert!(model.is_live());
    }

    #[test]
    fn a_user_message_encodes_to_the_standard_shape() {
        let encoded = request(&chat(false), &[user("你好")]);

        assert_eq!(
            encoded,
            serde_json::json!({
                "model": "test-model",
                "messages": [{ "role": "user", "content": "你好" }],
                "stream": false
            })
        );
    }

    #[test]
    fn several_messages_keep_their_order_and_roles() {
        use crate::context::{assistant, system};

        let encoded = request(
            &chat(false),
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
        let mut message = assistant("答案");
        message.reasoning_content = Some("推理过程".to_string());

        let encoded = request(&chat(true), &[message]);

        assert_eq!(
            encoded["messages"][0],
            serde_json::json!({ "role": "assistant", "content": "答案" })
        );
    }

    #[test]
    fn an_unknown_field_is_refused_instead_of_silently_dropped() {
        let mut message = user("你好");
        message.name = Some("甲".to_string());

        let error = chat(false)
            .encode(&[message])
            .expect_err("带 name 应当被拒绝，而不是悄悄丢掉");

        assert_eq!(error.field(), Some("name"));
    }

    #[test]
    fn tool_calls_are_refused_until_the_client_implements_them() {
        let message =
            Message::assistant_tool_calls(vec![ToolCall::new("call_1", "read_file", "{}")]);

        let error = chat(false)
            .encode(&[message])
            .expect_err("带 tool_calls 应当被拒绝");

        assert_eq!(error.field(), Some("tool_calls"));
    }

    #[test]
    fn a_tool_result_is_refused_until_the_client_implements_them() {
        let error = chat(false)
            .encode(&[Message::tool("call_1", "结果")])
            .expect_err("带 tool_call_id 应当被拒绝");

        assert_eq!(error.field(), Some("tool_call_id"));
    }

    #[test]
    fn decode_goes_through_the_dialect() {
        let reply = chat(false)
            .decode(
                r#"{
                    "choices": [{
                        "message": { "content": "答案" },
                        "finish_reason": "stop"
                    }]
                }"#,
            )
            .expect("正常响应应当解析");

        assert_eq!(reply.text, "答案");
    }

    #[test]
    fn an_unconfigured_endpoint_is_not_ready_and_says_so() {
        let unbound = Chat::new(ChatSpec {
            kind: "test",
            dialect: &OpenAi,
            endpoint: String::new(),
            api_key: String::new(),
            model: "test-model".to_string(),
            options: ChatOptions::default(),
            timeout: REMOTE_TIMEOUT,
        });

        assert!(!unbound.ready(), "端点未定不能报就绪");

        let error = unbound
            .complete(&[user("你好")])
            .expect_err("端点未就绪应当明确报错");
        assert!(error.contains("尚未就绪"), "{error}");
    }

    #[test]
    fn an_endpoint_can_be_bound_once_after_construction() {
        let unbound = Chat::new(ChatSpec {
            kind: "test",
            dialect: &OpenAi,
            endpoint: String::new(),
            api_key: String::new(),
            model: "test-model".to_string(),
            options: ChatOptions::default(),
            timeout: REMOTE_TIMEOUT,
        });

        assert!(unbound.set_endpoint("http://127.0.0.1:8080".to_string()));
        assert_eq!(unbound.endpoint(), Some("http://127.0.0.1:8080"));
        // 第二个提供者不能悄悄改掉端点
        assert!(!unbound.set_endpoint("http://127.0.0.1:9090".to_string()));
        assert_eq!(unbound.endpoint(), Some("http://127.0.0.1:8080"));
    }
}
