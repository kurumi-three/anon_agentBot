//! 通用文本后端基座：实现 [`LlmModel`] 的骨架，服务商只填方言。
//!
//! ```text
//! complete(messages) = encode(messages) → transport.post_json(url) → dialect.decode(body)
//! ```
//!
//! 唯一骨架：实现者不重写调用顺序，只改 [`Dialect`] 的钩子（路径、鉴权、附加字段、解码）。
//!
//! 放 api crate 是因为**插件也要能复用**（插件依赖不到 bin crate），代价是引入 `serde` / `ureq`。
//! [`LlmModel`] 是契约（跨 dylib），本类型是实现，因此 [`Dialect`] 加钩子不升 `ABI_VERSION`。
//!
//! 端点放在 [`OnceLock`]：远端装配期就定，托管本地后端等 `prewarm` 回填；
//! 未就绪时 `complete` 明确报错，而不是连一个空地址。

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
