//! Anthropic 兼容 Messages 协议族：`/v1/messages` 后端。
//!
//! 与 [`super::Chat`]（OpenAI 兼容族）并列为第二套协议族：请求顶层形状（`system` 独立、
//! content 是 block 数组）、流式事件（`message_start` / `content_block_delta` / `message_stop`）、
//! 工具调用（`tool_use` / `tool_result` block）都不同，所以是**独立基座**而不是
//! [`super::Dialect`] 的钩子 —— 把两族差异塞进同一个 trait 会把它变成万能适配器。
//! 共用的是 [`Transport`] 与 `chat::images` 的预算层。
//!
//! 覆盖：文本、工具声明与工具调用、图片（base64 与 `file_id` 两种 `source`）、
//! SSE 流式、`x-api-key` 鉴权；图片预算与旧图 offload 与 OpenAI 族共用 `chat::images`。
//! 尚未覆盖、按注释降级的：thinking 签名回放（因此不发送 `thinking`，推理档位在本后端
//! 不生效）、`tool_addition` / `tool_removal` 等扩展 block。

use std::borrow::Cow;
use std::collections::{BTreeMap, HashMap};
use std::io::BufRead;
use std::sync::Mutex;
use std::time::Duration;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::agent::Usage;
use crate::context::message::{ImagePart, Message, Role, ToolCall};
use crate::model::{Delta, Fatal, LlmModel, Model, ModelOptions, Reply};
use crate::tool::Tool;

use super::dialect::empty_reply_reason;
use super::files::{self, FILES_BETA, FilesClient};
use super::images::{self, ImageBudget};
use super::stream;
use super::transport::Transport;
use super::wire::base64_encode;

/// 协议版本头：Messages 的必需值，服务端按它解释 block 形状。
pub const ANTHROPIC_VERSION: &str = "2023-06-01";

/// `max_tokens` 缺省值：Messages 协议**必填**这一项，缺了就是 400。
const DEFAULT_MAX_TOKENS: u32 = 8192;

/// 装配一个 Messages 后端所需的全部输入。
pub struct MessagesSpec {
    /// 身份名（`Model::name`），如 `"deepseek-messages"`。
    pub kind: &'static str,
    /// API 基础地址（如 `https://api.deepseek.com/anthropic`）；会规整成 `.../v1/messages`。
    pub endpoint: String,
    /// 密钥（`x-api-key`）；空串表示不鉴权（本地网关）。
    pub api_key: String,
    /// 模型名。
    pub model: String,
    /// 通用选项（推理档位在本后端不生效，见模块头）。
    pub options: ModelOptions,
    /// 一次请求的时限。
    pub timeout: Duration,
    /// 这条路线收不收图片输入（Messages 的图片 block 支持 base64 与 `file_id` 两种）。
    pub supports_images: bool,
    /// 请求级图片预算：编码前把超预算的最老图片换成文本占位。
    pub image_budget: ImageBudget,
    /// Files API 基础地址；`None` 表示不启用上传（图片一律 base64）。
    pub files: Option<String>,
}

/// Anthropic 兼容 Messages 后端。
pub struct Messages {
    kind: &'static str,
    /// 完整请求地址；空串表示端点未配置。
    url: String,
    api_key: String,
    model: String,
    /// 运行参数；与 [`super::Chat`] 一样可以在对话中改（`Mutex` 而不是 `OnceLock`）。
    options: Mutex<ModelOptions>,
    transport: Transport,
    /// 这条路线收不收图片输入。
    supports_images: bool,
    /// 请求级图片预算；路线不收图时不用。
    image_budget: ImageBudget,
    /// Files API 客户端；`None` 表示图片走 base64。
    files: Option<FilesClient>,
}

impl Messages {
    /// 按 spec 装配。
    pub fn new(spec: MessagesSpec) -> Self {
        // 文件上传与消息请求用同一个密钥；基础地址为空视为不启用
        let files = spec
            .files
            .as_deref()
            .and_then(|base| FilesClient::new(base, spec.api_key.clone()));

        Self {
            kind: spec.kind,
            url: messages_url(&spec.endpoint),
            api_key: spec.api_key,
            model: spec.model,
            options: Mutex::new(spec.options),
            transport: Transport::new(spec.timeout),
            supports_images: spec.supports_images,
            image_budget: spec.image_budget,
            files,
        }
    }

    /// 模型名（配置来的动态值）。
    pub fn model(&self) -> &str {
        &self.model
    }

    /// 鉴权头：`x-api-key` + 协议版本；这次请求带 `file_id` 时再加 beta 头。
    fn headers(&self, with_files: bool) -> Vec<(&'static str, String)> {
        let mut headers = vec![("anthropic-version", ANTHROPIC_VERSION.to_string())];

        if with_files {
            headers.push(("anthropic-beta", FILES_BETA.to_string()));
        }

        if !self.api_key.trim().is_empty() {
            headers.push(("x-api-key", self.api_key.clone()));
        }

        headers
    }

    /// 按预算投影一次请求；路线不收图时原样返回（编码时按"整批丢弃"降级）。
    fn project<'a>(&self, messages: &'a [Message]) -> Cow<'a, [Message]> {
        if self.supports_images {
            images::project(messages, &self.image_budget)
        } else {
            Cow::Borrowed(messages)
        }
    }

    /// 确保这次要发的图片都有 `file_id`；未启用 Files API 时返回空表（图片走 base64）。
    fn resolve_files(&self, messages: &[Message]) -> Result<HashMap<u64, String>, String> {
        let Some(files) = &self.files else {
            return Ok(HashMap::new());
        };

        let mut ids = HashMap::new();

        for message in messages {
            for image in &message.images {
                let key = files::image_key(image);

                if ids.contains_key(&key) {
                    continue;
                }

                ids.insert(key, files.file_id(image)?);
            }
        }

        Ok(ids)
    }

    /// 构造请求体：`stream` 决定走一次性还是流式。
    fn build_request(
        &self,
        messages: &[Message],
        tools: &[&'static dyn Tool],
        stream: bool,
        file_ids: &HashMap<u64, String>,
    ) -> Result<String, Fatal> {
        let options = *self.options.lock().unwrap();
        let mut system = String::new();
        let mut wire: Vec<WireMessage> = Vec::with_capacity(messages.len());

        for message in messages {
            if message.name.is_some() {
                return Err(Fatal::unsupported(
                    "name",
                    "Messages 协议没有消息级 name 字段",
                ));
            }

            match message.role {
                Role::System => {
                    let Some(content) = meaningful(message.content.as_deref()) else {
                        continue;
                    };

                    if !system.is_empty() {
                        system.push_str("\n\n");
                    }

                    system.push_str(content);
                }
                Role::User => {
                    let mut text = message.content.clone();
                    let mut blocks = Vec::new();

                    // 路线不收图时与 OpenAI 族同一降级：丢图、把事实写进正文
                    if !self.supports_images && !message.images.is_empty() {
                        text = Some(super::omitted_images_text(text));
                    }

                    if let Some(content) = meaningful(text.as_deref()) {
                        blocks.push(WireBlock::text(content));
                    }

                    if self.supports_images {
                        push_images(&mut blocks, &message.images, file_ids);
                    }

                    if blocks.is_empty() {
                        continue;
                    }

                    wire.push(WireMessage {
                        role: "user",
                        content: blocks,
                    });
                }
                Role::Assistant => {
                    let mut blocks: Vec<WireBlock> = Vec::new();

                    if let Some(content) = meaningful(message.content.as_deref()) {
                        blocks.push(WireBlock::text(content));
                    }

                    // 历史里的 reasoning_content 不回放：thinking 未启用，
                    // 带 signature 的回放还没做（不接受无签名的 thinking block）
                    for call in &message.tool_calls {
                        blocks.push(WireBlock::tool_use(
                            &call.id,
                            &call.function.name,
                            tool_input(&call.function.arguments),
                        ));
                    }

                    if blocks.is_empty() {
                        continue;
                    }

                    wire.push(WireMessage {
                        role: "assistant",
                        content: blocks,
                    });
                }
                Role::Tool => {
                    let Some(call_id) = message.tool_call_id.as_deref() else {
                        return Err(Fatal::unsupported(
                            "tool_call_id",
                            "role=tool 的消息必须带 tool_call_id（与助手回合的调用 id 配对）",
                        ));
                    };

                    let mut text = message.content.clone();
                    let mut content = Vec::new();

                    if !self.supports_images && !message.images.is_empty() {
                        text = Some(super::omitted_images_text(text));
                    }

                    if let Some(content_text) = meaningful(text.as_deref()) {
                        content.push(WireBlock::text(content_text));
                    }

                    if self.supports_images {
                        push_images(&mut content, &message.images, file_ids);
                    }

                    wire.push(WireMessage {
                        role: "user",
                        content: vec![WireBlock::tool_result(call_id, content)],
                    });
                }
            }
        }

        let request = WireRequest {
            model: &self.model,
            max_tokens: options.max_tokens.unwrap_or(DEFAULT_MAX_TOKENS),
            stream,
            system: (!system.is_empty()).then_some(system),
            messages: wire,
            tools: encode_tools(tools)?,
        };

        serde_json::to_string(&request)
            .map_err(|error| Fatal::build(format!("序列化失败：{error}")))
    }
}

impl Model for Messages {
    fn name(&self) -> &'static str {
        self.kind
    }

    fn ready(&self) -> bool {
        !self.url.is_empty()
    }

    fn label(&self) -> String {
        format!("{}:{}", self.kind, self.model)
    }
}

impl LlmModel for Messages {
    fn is_live(&self) -> bool {
        true
    }

    /// 远端后端把参数放在进程内：输出上限能在对话中改（推理档位本后端不生效）。
    fn options(&self) -> Option<ModelOptions> {
        Some(*self.options.lock().unwrap())
    }

    fn configure(&self, options: ModelOptions) -> bool {
        if options.max_tokens == Some(0) {
            return false;
        }

        *self.options.lock().unwrap() = options;

        true
    }

    /// 纯编码：不做网络（因此不会上传），图片一律 base64。
    fn encode(&self, messages: &[Message], tools: &[&'static dyn Tool]) -> Result<String, Fatal> {
        let projected = self.project(messages);

        self.build_request(projected.as_ref(), tools, false, &HashMap::new())
    }

    fn accepts_images(&self) -> bool {
        self.supports_images
    }

    fn decode(&self, body: &str) -> Result<Reply, String> {
        decode_body(body, self.kind)
    }

    /// 编码 → 发送 → 解码；端点未配置时明确报出来。
    fn complete(&self, messages: &[Message], tools: &[&'static dyn Tool]) -> Result<Reply, String> {
        if self.url.is_empty() {
            return Err("Messages 端点未配置（请在 params.endpoint 里给出基础地址）".to_string());
        }

        let projected = self.project(messages);
        let file_ids = self.resolve_files(projected.as_ref())?;
        let body = self
            .build_request(projected.as_ref(), tools, false, &file_ids)
            .map_err(|fatal| fatal.to_string())?;
        let response =
            self.transport
                .post_json(&self.url, &self.headers(!file_ids.is_empty()), &body)?;

        self.decode(&response)
    }

    /// 流式调用：走 SSE，逐块把增量回调出去。
    fn stream(
        &self,
        messages: &[Message],
        tools: &[&'static dyn Tool],
        on_delta: &mut dyn FnMut(Delta),
    ) -> Result<Reply, String> {
        if self.url.is_empty() {
            return Err("Messages 端点未配置（请在 params.endpoint 里给出基础地址）".to_string());
        }

        let projected = self.project(messages);
        let file_ids = self.resolve_files(projected.as_ref())?;
        let body = self
            .build_request(projected.as_ref(), tools, true, &file_ids)
            .map_err(|fatal| fatal.to_string())?;
        let reader = self.transport.post_json_stream(
            &self.url,
            &self.headers(!file_ids.is_empty()),
            &body,
        )?;

        decode_stream(reader, self.kind, on_delta)
    }
}

/// 空正文与纯空白正文都不进请求体（Messages 不接受空 content 数组）。
fn meaningful(content: Option<&str>) -> Option<&str> {
    content.filter(|content| !content.trim().is_empty())
}

/// 历史工具调用的参数：Messages 要 JSON 对象；解析不了的历史按空对象回放。
///
/// 参数是模型给的原始文本，可能被截断 —— 只丢弃参数，不丢整条历史。
fn tool_input(arguments: &str) -> Value {
    match serde_json::from_str(arguments) {
        Ok(value @ Value::Object(_)) => value,
        _ => Value::Object(Default::default()),
    }
}

/// 基础地址 → 完整 Messages 地址（缺 `/v1` 时补上，与各家基础地址的写法对齐）。
fn messages_url(base: &str) -> String {
    let base = base.trim().trim_end_matches('/');

    if base.is_empty() {
        return String::new();
    }

    if base.ends_with("/v1") {
        format!("{base}/messages")
    } else {
        format!("{base}/v1/messages")
    }
}

// ── 请求形状 ─────────────────────────────────────────────────────────────

#[derive(Serialize)]
struct WireRequest<'a> {
    model: &'a str,
    max_tokens: u32,
    stream: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    system: Option<String>,
    messages: Vec<WireMessage>,
    #[serde(skip_serializing_if = "Option::is_none")]
    tools: Option<Vec<WireTool>>,
}

#[derive(Serialize)]
struct WireMessage {
    role: &'static str,
    content: Vec<WireBlock>,
}

#[derive(Serialize)]
#[serde(tag = "type")]
enum WireBlock {
    #[serde(rename = "text")]
    Text { text: String },
    #[serde(rename = "image")]
    Image { source: ImageSource },
    #[serde(rename = "tool_use")]
    ToolUse {
        id: String,
        name: String,
        input: Value,
    },
    #[serde(rename = "tool_result")]
    ToolResult {
        tool_use_id: String,
        content: Vec<WireBlock>,
    },
}

/// 图片来源：服务端能拉取的文件引用，或内联 base64。
#[derive(Serialize)]
#[serde(tag = "type")]
enum ImageSource {
    #[serde(rename = "base64")]
    Base64 { media_type: String, data: String },
    #[serde(rename = "file")]
    File { file_id: String },
}

impl WireBlock {
    fn text(text: impl Into<String>) -> Self {
        Self::Text { text: text.into() }
    }

    /// 一张图 → 图片 block；有 `file_id` 用引用，否则内联 base64。
    fn image(image: &ImagePart, file_id: Option<&str>) -> Self {
        let source = match file_id {
            Some(file_id) => ImageSource::File {
                file_id: file_id.to_string(),
            },
            None => ImageSource::Base64 {
                media_type: image.media_type.mime().to_string(),
                data: base64_encode(&image.data),
            },
        };

        Self::Image { source }
    }

    fn tool_use(id: impl Into<String>, name: impl Into<String>, input: Value) -> Self {
        Self::ToolUse {
            id: id.into(),
            name: name.into(),
            input,
        }
    }

    fn tool_result(tool_use_id: impl Into<String>, content: Vec<WireBlock>) -> Self {
        Self::ToolResult {
            tool_use_id: tool_use_id.into(),
            content,
        }
    }
}

/// 一批图片 → 图片 block（有 `file_id` 用引用，否则内联 base64）。
fn push_images(blocks: &mut Vec<WireBlock>, images: &[ImagePart], file_ids: &HashMap<u64, String>) {
    for image in images {
        let file_id = file_ids.get(&files::image_key(image)).map(String::as_str);

        blocks.push(WireBlock::image(image, file_id));
    }
}

#[derive(Serialize)]
struct WireTool {
    name: &'static str,
    description: &'static str,
    input_schema: Value,
}

/// 工具清单 → 声明；空表返回 `None`（请求体里不出现 `tools`）。
fn encode_tools(tools: &[&'static dyn Tool]) -> Result<Option<Vec<WireTool>>, Fatal> {
    if tools.is_empty() {
        return Ok(None);
    }

    let mut wire = Vec::with_capacity(tools.len());

    for tool in tools {
        let parameters = tool.parameters().trim();
        let input_schema = if parameters.is_empty() {
            Value::Object(Default::default())
        } else {
            serde_json::from_str(parameters).map_err(|error| {
                Fatal::build(format!(
                    "工具「{}」的 parameters 不是合法 JSON：{error}",
                    tool.name()
                ))
            })?
        };

        wire.push(WireTool {
            name: tool.name(),
            description: tool.description(),
            input_schema,
        });
    }

    Ok(Some(wire))
}

// ── 响应形状 ─────────────────────────────────────────────────────────────

#[derive(Deserialize)]
struct ResponseBody {
    #[serde(default)]
    content: Vec<ContentBlock>,
    #[serde(default)]
    stop_reason: Option<String>,
    #[serde(default)]
    usage: Option<WireUsage>,
}

/// 响应里的一个内容 block；只认三种，其余忽略（扩展 block 不影响正文与调用）。
#[derive(Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
enum ContentBlock {
    Text {
        #[serde(default)]
        text: String,
    },
    ToolUse {
        id: String,
        name: String,
        #[serde(default)]
        input: Value,
    },
    Thinking {
        #[serde(default)]
        thinking: String,
    },
    #[serde(other)]
    Other,
}

#[derive(Deserialize)]
struct WireUsage {
    #[serde(default)]
    input_tokens: u32,
    #[serde(default)]
    output_tokens: u32,
}

#[derive(Deserialize)]
struct ErrorBody {
    error: ErrorDetail,
}

#[derive(Deserialize)]
struct ErrorDetail {
    #[serde(default)]
    message: String,
}

/// 2xx 里可能出现的错误信封 → 可读原因；不是错误信封就返回原文的解析失败。
fn error_message(body: &str) -> Option<String> {
    let failure: ErrorBody = serde_json::from_str(body).ok()?;
    let message = failure.error.message.trim();

    if message.is_empty() {
        None
    } else {
        Some(message.to_string())
    }
}

/// 响应体 → canonical 回复。
///
/// 错误信封先判：正常响应的 `content` 有默认值，先解析正文会把
/// `{"type":"error",...}` 认成"空内容"，把真正的原因盖掉。
fn decode_body(body: &str, backend: &str) -> Result<Reply, String> {
    if let Some(message) = error_message(body) {
        return Err(format!("「{backend}」返回错误：{message}"));
    }

    let response: ResponseBody = serde_json::from_str(body)
        .map_err(|error| format!("「{backend}」响应解析失败：{error}"))?;

    collect(
        response.content,
        response.stop_reason,
        response.usage,
        backend,
    )
}

/// 内容 block 列表 → canonical 回复（非流式与流式收尾共用）。
fn collect(
    content: Vec<ContentBlock>,
    stop_reason: Option<String>,
    usage: Option<WireUsage>,
    backend: &str,
) -> Result<Reply, String> {
    let mut text = String::new();
    let mut reasoning = String::new();
    let mut tool_calls = Vec::new();

    for block in content {
        match block {
            ContentBlock::Text { text: value } => text.push_str(&value),
            ContentBlock::Thinking { thinking } => reasoning.push_str(&thinking),
            ContentBlock::ToolUse { id, name, input } => {
                tool_calls.push(ToolCall::new(id, name, input_arguments(input)))
            }
            ContentBlock::Other => {}
        }
    }

    let finish_reason = stop_reason.map(|stop| finish_reason(stop.as_str()));
    let reasoning = (!reasoning.is_empty()).then_some(reasoning);

    if text.trim().is_empty() && reasoning.is_none() && tool_calls.is_empty() {
        return Err(empty_reply_reason(&finish_reason, backend));
    }

    let usage = usage.map(|usage| {
        Usage::new(
            usage.input_tokens,
            usage.output_tokens,
            usage.input_tokens.saturating_add(usage.output_tokens),
        )
    });

    Ok(Reply {
        text,
        reasoning,
        tool_calls,
        usage,
        finish_reason,
    })
}

/// 工具调用参数：Messages 给的是 JSON 对象，契约要的是原始 JSON 文本。
fn input_arguments(input: Value) -> String {
    match input {
        Value::Null => "{}".to_string(),
        value => value.to_string(),
    }
}

/// 结束原因 → OpenAI 口径（agent 循环按 `stop` / `tool_calls` / `length` 判定）。
fn finish_reason(stop: &str) -> String {
    match stop {
        "end_turn" | "stop_sequence" => "stop".to_string(),
        "tool_use" => "tool_calls".to_string(),
        "max_tokens" => "length".to_string(),
        other => other.to_string(),
    }
}

// ── 流式 ─────────────────────────────────────────────────────────────────

/// 解析一段 SSE 流：增量交给 `on_delta`，返回最终回复。
fn decode_stream(
    reader: Box<dyn BufRead>,
    backend: &str,
    on_delta: &mut dyn FnMut(Delta),
) -> Result<Reply, String> {
    let mut accumulator = StreamAccumulator::default();

    stream::read_sse(reader, &mut |payload| {
        accumulator.consume(payload, backend, on_delta)
    })?;

    accumulator.finish(backend)
}

/// 一个 SSE 事件；字段按需取，未用到的保持 `None`。
#[derive(Deserialize)]
struct StreamEvent {
    #[serde(rename = "type")]
    kind: String,
    #[serde(default)]
    message: Option<StreamStart>,
    #[serde(default)]
    index: Option<usize>,
    #[serde(default)]
    content_block: Option<ContentBlock>,
    #[serde(default)]
    delta: Option<Value>,
    #[serde(default)]
    usage: Option<WireUsage>,
    #[serde(default)]
    error: Option<ErrorDetail>,
}

#[derive(Deserialize)]
struct StreamStart {
    #[serde(default)]
    usage: Option<WireUsage>,
}

/// 一次流式响应的累加状态。
#[derive(Default)]
struct StreamAccumulator {
    /// 输入 / 输出 token（`message_start` 给输入，`message_delta` 给输出）。
    usage: Option<WireUsage>,
    /// 结束原因（已映射成 OpenAI 口径）。
    finish_reason: Option<String>,
    /// 按 block index 归并的内容块。
    blocks: BTreeMap<usize, BlockState>,
}

struct BlockState {
    kind: BlockKind,
    text: String,
    /// 工具调用的参数分片（`input_json_delta` 拼接）。
    json: String,
}

enum BlockKind {
    Text,
    Thinking,
    ToolUse { id: String, name: String },
    Other,
}

impl StreamAccumulator {
    /// 处理一条 `data:` 负载；返回是否是结束标记 `message_stop`。
    fn consume(
        &mut self,
        payload: &str,
        backend: &str,
        on_delta: &mut dyn FnMut(Delta),
    ) -> Result<bool, String> {
        let event: StreamEvent = serde_json::from_str(payload)
            .map_err(|error| format!("「{backend}」流式响应解析失败：{error}"))?;

        match event.kind.as_str() {
            "message_start" => {
                if let Some(usage) = event.message.and_then(|message| message.usage) {
                    self.usage = Some(usage);
                }
            }
            "content_block_start" => self.start_block(event, on_delta),
            "content_block_delta" => self.apply_delta(event, on_delta),
            "content_block_stop" => {}
            "message_delta" => {
                if let Some(delta) = event.delta.as_ref()
                    && let Some(stop) = delta.get("stop_reason").and_then(Value::as_str)
                {
                    self.finish_reason = Some(finish_reason(stop));
                }

                if let Some(usage) = event.usage {
                    self.merge_usage(usage);
                }
            }
            "message_stop" => return Ok(true),
            "error" => {
                let message = event
                    .error
                    .and_then(|error| {
                        let message = error.message.trim();

                        (!message.is_empty()).then(|| message.to_string())
                    })
                    .unwrap_or_else(|| "流式响应中途报错（没有给出原因）".to_string());

                return Err(format!("「{backend}」返回错误：{message}"));
            }
            // ping 与扩展事件：不影响正文与调用
            _ => {}
        }

        Ok(false)
    }

    /// 开一个内容块：记录类型，正文 / 推理的初始内容也回调。
    fn start_block(&mut self, event: StreamEvent, on_delta: &mut dyn FnMut(Delta)) {
        let (Some(index), Some(block)) = (event.index, event.content_block) else {
            return;
        };

        let state = match block {
            ContentBlock::Text { text } => {
                emit(&text, Delta::Text, on_delta);

                BlockState {
                    kind: BlockKind::Text,
                    text,
                    json: String::new(),
                }
            }
            ContentBlock::Thinking { thinking } => {
                emit(&thinking, Delta::Reasoning, on_delta);

                BlockState {
                    kind: BlockKind::Thinking,
                    text: thinking,
                    json: String::new(),
                }
            }
            ContentBlock::ToolUse { id, name, .. } => BlockState {
                kind: BlockKind::ToolUse { id, name },
                text: String::new(),
                json: String::new(),
            },
            ContentBlock::Other => BlockState {
                kind: BlockKind::Other,
                text: String::new(),
                json: String::new(),
            },
        };

        self.blocks.insert(index, state);
    }

    /// 处理一条增量：正文 / 推理回调出去，工具参数只累积。
    fn apply_delta(&mut self, event: StreamEvent, on_delta: &mut dyn FnMut(Delta)) {
        let (Some(index), Some(delta)) = (event.index, event.delta) else {
            return;
        };

        let Some(state) = self.blocks.get_mut(&index) else {
            return;
        };

        match delta
            .get("type")
            .and_then(Value::as_str)
            .unwrap_or_default()
        {
            "text_delta" => {
                let text = delta
                    .get("text")
                    .and_then(Value::as_str)
                    .unwrap_or_default();

                if !text.is_empty() {
                    state.text.push_str(text);
                    on_delta(Delta::Text(text.to_string()));
                }
            }
            "thinking_delta" => {
                let text = delta
                    .get("thinking")
                    .and_then(Value::as_str)
                    .unwrap_or_default();

                if !text.is_empty() {
                    state.text.push_str(text);
                    on_delta(Delta::Reasoning(text.to_string()));
                }
            }
            "input_json_delta" => {
                if let Some(partial) = delta.get("partial_json").and_then(Value::as_str) {
                    state.json.push_str(partial);
                }
            }
            // signature_delta 与扩展增量：当前不回放签名，忽略
            _ => {}
        }
    }

    /// 合并用量：`message_start` 给输入、`message_delta` 给输出，两处都要保住。
    fn merge_usage(&mut self, usage: WireUsage) {
        let merged = self.usage.take().unwrap_or(WireUsage {
            input_tokens: 0,
            output_tokens: 0,
        });

        self.usage = Some(WireUsage {
            input_tokens: merged.input_tokens.max(usage.input_tokens),
            output_tokens: usage.output_tokens,
        });
    }

    /// 收尾：按 block 顺序拼成 canonical 回复；整段没有内容时按"空回复"报错。
    fn finish(self, backend: &str) -> Result<Reply, String> {
        let mut content = Vec::with_capacity(self.blocks.len());

        for block in self.blocks.into_values() {
            content.push(match block.kind {
                BlockKind::Text => ContentBlock::Text { text: block.text },
                BlockKind::Thinking => ContentBlock::Thinking {
                    thinking: block.text,
                },
                BlockKind::ToolUse { id, name } => ContentBlock::ToolUse {
                    id,
                    name,
                    input: tool_input(&block.json),
                },
                BlockKind::Other => ContentBlock::Other,
            });
        }

        collect(content, self.finish_reason, self.usage, backend)
    }
}

/// 非空正文才回调（空增量没有信息量）。
fn emit(text: &str, delta: fn(String) -> Delta, on_delta: &mut dyn FnMut(Delta)) {
    if !text.is_empty() {
        on_delta(delta(text.to_string()));
    }
}
