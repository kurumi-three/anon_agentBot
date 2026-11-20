//! 通用文本后端基座：实现 [`LlmModel`] 的骨架，服务商只填方言。
//!
//! ```text
//! complete(messages, tools) = encode(messages, tools) → transport.post_json(url) → dialect.decode(body)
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
pub mod files;
mod images;
pub mod messages;
pub mod presets;
mod stream;
mod transport;
mod wire;

use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

use serde::Deserialize;

use crate::context::message::ImagePart;
use crate::context::{Message, Role};
use crate::model::{Delta, Fatal, LlmModel, Model, Reply};
use crate::provider::{LoadError, LoadSpec};
use crate::tool::Tool;

pub use self::dialect::{Dialect, OpenAi};
pub use self::images::ImageBudget;
pub use self::presets::{PRESETS, Preset};
pub use crate::model::{ModelOptions, Reasoning};

pub use self::transport::Transport;

use self::wire::{
    ChatRequest, WireContent, WireFunctionCall, WireImageUrl, WireMessage, WirePart, WireTool,
    WireToolCall, WireToolFunction,
};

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
    /// 通用选项（推理档位、输出上限）；可由界面对话中修改。
    pub options: ModelOptions,
    /// 一次请求的时限。
    pub timeout: Duration,
    /// 这条路线收不收图片输入（配置 `params.images`）。
    pub supports_images: bool,
    /// 请求级图片预算：编码前把超预算的最老图片换成文本占位。
    pub image_budget: ImageBudget,
}

/// 通用文本后端：协议 + 传输 + 方言组合出的一个 [`LlmModel`]。
pub struct Chat {
    kind: &'static str,
    dialect: &'static dyn Dialect,
    /// 端点；托管后端由 `prewarm` 在子进程就绪后回填。
    endpoint: OnceLock<String>,
    api_key: String,
    model: String,
    /// 运行参数；界面可以随时改（`Mutex` 而不是 `OnceLock`）。
    options: Mutex<ModelOptions>,
    transport: Transport,
    /// 这条路线收不收图片输入。
    supports_images: bool,
    /// 请求级图片预算；路线不收图时不用。
    image_budget: ImageBudget,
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
        let supports_images = spec.supports_images;
        let image_budget = spec.image_budget;

        let chat = Self {
            kind,
            dialect,
            endpoint: OnceLock::new(),
            api_key,
            model,
            options: Mutex::new(options),
            transport,
            supports_images,
            image_budget,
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

    /// 构造请求体：`stream` 决定走一次性还是流式。
    ///
    /// 两种形态共用同一份编码逻辑，差别只在 `stream` 字段与调用方的读取方式。
    fn build_request(
        &self,
        messages: &[Message],
        tools: &[&'static dyn Tool],
        stream: bool,
    ) -> Result<String, Fatal> {
        // 参数可以在对话中改（界面面板），每次请求取一次当时的快照
        let options = *self.options.lock().unwrap();
        let mut extra = serde_json::Map::new();
        self.dialect.extend_request(&mut extra, &options);

        // 思考模式回传规则：请求带工具时历史轮次的 reasoning_content 必须回传，
        // 否则 DeepSeek 直接 400；不带工具时各家会忽略、个别后端会拒收，所以只在需要时带上
        let echo_reasoning = !tools.is_empty() && self.dialect.echo_reasoning();

        // 图片在历史里常驻，每轮都会被重新编码：编码前先按预算把超出的最老图片换成占位，
        // 否则长会话迟早撞上请求体上限。历史本身不动，占位只是这一次请求的投影。
        // 路线不收图时不用算（`encode_message` 已经按"整批丢弃"处理并写明原因）。
        let projected = if self.supports_images {
            self::images::project(messages, &self.image_budget)
        } else {
            std::borrow::Cow::Borrowed(messages)
        };
        let messages = projected.as_ref();

        let mut wire = Vec::with_capacity(messages.len());
        let mut pending_images: Vec<ImagePart> = Vec::new();

        for message in messages {
            // 图片只能在工具结果之后整批发：OpenAI 兼容协议里 tool 消息的内容收字符串，
            // 且多条工具结果必须连续，插在中间会破坏配对
            if !pending_images.is_empty() && message.role != Role::Tool {
                flush_images(&mut wire, &mut pending_images);
            }

            wire.push(encode_message(
                message,
                echo_reasoning,
                self.supports_images,
                &mut pending_images,
            )?);
        }

        flush_images(&mut wire, &mut pending_images);

        let request = ChatRequest {
            model: &self.model,
            messages: wire,
            stream,
            max_tokens: options.max_tokens,
            tools: encode_tools(tools)?,
            extra,
        };

        serde_json::to_string(&request)
            .map_err(|error| Fatal::build(format!("序列化失败：{error}")))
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

    fn accepts_images(&self) -> bool {
        self.supports_images
    }

    /// 远端后端把参数放在进程内：推理档位与输出上限都能在对话中改。
    fn options(&self) -> Option<ModelOptions> {
        Some(*self.options.lock().unwrap())
    }

    /// 只做基本校验：输出上限为 0 没有意义（当成非法值拒绝），其余原样收下。
    fn configure(&self, options: ModelOptions) -> bool {
        if options.max_tokens == Some(0) {
            return false;
        }

        *self.options.lock().unwrap() = options;

        true
    }

    /// canonical 上下文 + 工具清单 → OpenAI 兼容请求体（含方言附加字段）。
    ///
    /// 整请求级：逐条过 [`encode_message`]，而不是散在各处的字段映射。
    fn encode(&self, messages: &[Message], tools: &[&'static dyn Tool]) -> Result<String, Fatal> {
        self.build_request(messages, tools, false)
    }

    fn decode(&self, body: &str) -> Result<Reply, String> {
        self.dialect.decode(body, self.kind)
    }

    /// 编码 → 发送 → 解码。
    ///
    /// 端点未就绪（托管后端尚未拉起）时明确报出来，而不是连一个空地址。
    fn complete(&self, messages: &[Message], tools: &[&'static dyn Tool]) -> Result<Reply, String> {
        let Some(endpoint) = self.endpoint() else {
            return Err("本地模型端点尚未就绪（等待服务启动）".to_string());
        };

        let body = self
            .encode(messages, tools)
            .map_err(|fatal| fatal.to_string())?;
        let headers = self.dialect.auth_headers(&self.api_key);
        let url = format!("{endpoint}{}", self.dialect.path());
        let response = self.transport.post_json(&url, &headers, &body)?;

        self.decode(&response)
    }

    /// 流式调用：走 SSE，逐块把增量回调出去，最后拼成与 [`Chat::decode`] 同形的回复。
    fn stream(
        &self,
        messages: &[Message],
        tools: &[&'static dyn Tool],
        on_delta: &mut dyn FnMut(Delta),
    ) -> Result<Reply, String> {
        let Some(endpoint) = self.endpoint() else {
            return Err("本地模型端点尚未就绪（等待服务启动）".to_string());
        };

        let body = self
            .build_request(messages, tools, true)
            .map_err(|fatal| fatal.to_string())?;
        let headers = self.dialect.auth_headers(&self.api_key);
        let url = format!("{endpoint}{}", self.dialect.path());
        let reader = self.transport.post_json_stream(&url, &headers, &body)?;

        stream::decode_stream(reader, self.kind, on_delta)
    }
}

/// 一条 canonical 消息 → 一条 wire 消息。
///
/// 规则：
///
/// 1. `content` 总是出现（助手只发起工具调用时为 `null`）；
/// 2. `tool_calls` / `tool_call_id` 按角色配对：只有助手能发起调用，只有 `role: "tool"`
///    能带调用 id —— 配错是**编码错误**，当场点名字段，不静默改写；
/// 3. `reasoning_content` 只在 `echo_reasoning` 为真时回传（请求带工具且方言要求）；
/// 4. canonical 里有、这里编码不了的字段一律 [`Fatal::Unsupported`] 并**点名字段**。
///    静默丢弃会让一条本该 400 的请求看起来成功了。
fn encode_message(
    message: &Message,
    echo_reasoning: bool,
    allow_images: bool,
    pending_images: &mut Vec<ImagePart>,
) -> Result<WireMessage, Fatal> {
    if message.name.is_some() {
        return Err(Fatal::unsupported(
            "name",
            "OpenAI 兼容协议不发送该字段；它在 canonical 层也没有任何消费者，建议从 Message 里删除",
        ));
    }

    let is_tool_result = message.role == Role::Tool;

    if is_tool_result && message.tool_call_id.is_none() {
        return Err(Fatal::unsupported(
            "tool_call_id",
            "role=tool 的消息必须带 tool_call_id（与助手回合的调用 id 配对）",
        ));
    }

    if !is_tool_result && message.tool_call_id.is_some() {
        return Err(Fatal::unsupported(
            "tool_call_id",
            "只有 role=tool 的消息能带 tool_call_id",
        ));
    }

    if message.is_tool_call() && message.role != Role::Assistant {
        return Err(Fatal::unsupported(
            "tool_calls",
            "只有助手消息能发起工具调用",
        ));
    }

    let mut text = message.content.clone();
    let mut parts: Vec<WirePart> = Vec::new();

    if !message.images.is_empty() {
        match message.role {
            Role::User => {
                if allow_images {
                    // 用户消息本身就是 user：正文与图片可以同一条 content 数组
                    if let Some(content) = text.take().filter(|content| !content.is_empty()) {
                        parts.push(WirePart::Text { text: content });
                    }

                    for image in &message.images {
                        parts.push(image_part(image));
                    }
                } else {
                    text = Some(omitted_images_text(text));
                }
            }
            Role::Tool => {
                if allow_images {
                    // 工具结果的内容在协议里只收字符串：图片攒起来，等这一批工具结果之后再发
                    pending_images.extend(message.images.iter().cloned());
                } else {
                    text = Some(omitted_images_text(text));
                }
            }
            Role::Assistant | Role::System => {
                return Err(Fatal::unsupported(
                    "images",
                    "只有 user / tool 消息能带图片",
                ));
            }
        }
    }

    let content = if parts.is_empty() {
        text.map(WireContent::Text)
    } else {
        Some(WireContent::Parts(parts))
    };

    Ok(WireMessage {
        role: message.role.as_str(),
        content,
        reasoning_content: if echo_reasoning {
            message
                .reasoning_content
                .clone()
                .filter(|reasoning| !reasoning.is_empty())
        } else {
            None
        },
        tool_calls: if message.is_tool_call() {
            Some(
                message
                    .tool_calls
                    .iter()
                    .map(|call| WireToolCall {
                        id: call.id.clone(),
                        kind: "function".to_string(),
                        function: WireFunctionCall {
                            name: call.function.name.clone(),
                            arguments: call.function.arguments.clone(),
                        },
                    })
                    .collect(),
            )
        } else {
            None
        },
        tool_call_id: message.tool_call_id.clone(),
    })
}

/// 把一批工具结果的图片补成一条 `user` 消息（协议里图片只在 user 内容数组可用）。
fn flush_images(wire: &mut Vec<WireMessage>, images: &mut Vec<ImagePart>) {
    if images.is_empty() {
        return;
    }

    let mut parts = Vec::with_capacity(images.len() + 1);
    let mut text = String::from("Images produced by the preceding tool result(s):");

    for (index, image) in images.iter().enumerate() {
        let label = image.label.as_deref().unwrap_or("image");
        text.push_str(&format!("\n{}. {label}", index + 1));
        parts.push(image_part(image));
    }

    parts.insert(0, WirePart::Text { text });
    wire.push(WireMessage {
        role: "user",
        content: Some(WireContent::Parts(parts)),
        reasoning_content: None,
        tool_calls: None,
        tool_call_id: None,
    });
    images.clear();
}

/// 一张图片 → `image_url` 数据 URL 部件。
fn image_part(image: &ImagePart) -> WirePart {
    let data = self::wire::base64_encode(&image.data);

    WirePart::ImageUrl {
        image_url: WireImageUrl {
            url: format!("data:{};base64,{data}", image.media_type.mime()),
        },
    }
}

/// 路线不收图时，把丢弃事实写进正文（不静默丢数据）。
fn omitted_images_text(text: Option<String>) -> String {
    let mut text = text.unwrap_or_default();

    if !text.is_empty() && !text.ends_with('\n') {
        text.push('\n');
    }

    text.push_str("[image omitted: this model route does not accept images]");

    text
}

/// 工具清单 → wire 声明；空表返回 `None`（请求体里不出现 `tools`）。
///
/// 工具定义是 `&'static str` 的 JSON Schema 文本：解析在这里做一次，解析失败点出工具名 ——
/// 一个写坏 schema 的插件不该让整轮请求变成一个看不懂的 400。
fn encode_tools(tools: &[&'static dyn Tool]) -> Result<Option<Vec<WireTool>>, Fatal> {
    if tools.is_empty() {
        return Ok(None);
    }

    let mut wire = Vec::with_capacity(tools.len());

    for tool in tools {
        wire.push(WireTool {
            kind: "function",
            function: WireToolFunction {
                name: tool.name(),
                description: tool.description(),
                parameters: parse_parameters(*tool)?,
            },
        });
    }

    Ok(Some(wire))
}

/// 解析工具的 `parameters` 文本：空串表示无参数，否则必须是 JSON Schema 对象。
fn parse_parameters(tool: &dyn Tool) -> Result<Option<serde_json::Value>, Fatal> {
    let text = tool.parameters().trim();

    if text.is_empty() {
        return Ok(None);
    }

    let value: serde_json::Value = serde_json::from_str(text).map_err(|error| {
        Fatal::build(format!(
            "工具「{}」的 parameters 不是合法 JSON：{error}",
            tool.name()
        ))
    })?;

    if !value.is_object() {
        return Err(Fatal::build(format!(
            "工具「{}」的 parameters 必须是 JSON Schema 对象",
            tool.name()
        )));
    }

    Ok(Some(value))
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
    /// 推理档位：`off` / `low` / `high` / `max`（也认 `true` / `false`）；缺省 `high`。
    pub reasoning: Option<Reasoning>,
    /// 输出上限（token）；缺省交给服务端的默认值。
    pub max_tokens: Option<u32>,
    /// 这条路线收不收图片输入；`None` 时按预设的模型规则（如 `deepseek-flash` 收图）。
    pub images: Option<bool>,
    /// 请求级图片预算：一次请求最多带几张；缺省取 [`ImageBudget::default`]。写 `0` 表示一张都不带。
    pub max_images: Option<usize>,
    /// 请求级图片预算：一次请求图片的 base64 总量上限（字节）；缺省取 [`ImageBudget::default`]。
    pub max_image_bytes: Option<usize>,
}

/// 配置里既可以写档位名，也可以写旧的开关（`true` = 高强度、`false` = 关闭）。
///
/// 契约层（`model`）不引第三方依赖，所以 `Deserialize` 实现放在这一侧。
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
