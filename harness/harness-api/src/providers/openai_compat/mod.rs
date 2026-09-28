//! OpenAI 兼容适配器（`/chat/completions` + SSE）。
//!
//! 覆盖 DeepSeek 以及所有自称 OpenAI 兼容的端点（Ollama、LM Studio、其他厂商），
//! 各家差异通过配置暴露：
//!
//! | 差异点 | 处理方式 |
//! | --- | --- |
//! | 端点路径与鉴权 | `base_url` + `chat_path` + 可选 API Key，均可配置 |
//! | 推理参数（thinking） | [`ReasoningStyle`]，DeepSeek 与透传两种 |
//! | 推理内容回传 | `send_reasoning_content`，DeepSeek thinking + 工具场景必须开启 |
//! | 提供方专有字段 | `extra_body`，原样并入请求体 |

mod sse;
mod translate;
mod wire;

use std::time::Duration;

use async_trait::async_trait;
use futures::StreamExt;
use serde_json::{Map, Value};
use tokio::sync::mpsc;
use tokio_util::sync::CancellationToken;

use self::sse::SseDecoder;
use self::translate::{
    FrameOutcome, error_detail, to_wire_message, to_wire_tools, translate_frame,
};
use self::wire::{ChatCompletionRequest, StreamOptions};
use crate::error::{ProviderError, classify_status};
use crate::provider::{ChatProvider, ChatRequest, ModelSpec, ReasoningEffort};
use crate::stream::{ChatStream, FinishReason, StreamChunk};

/// DeepSeek 官方端点。
pub const DEEPSEEK_BASE_URL: &str = "https://api.deepseek.com";

/// DeepSeek 现役模型：`deepseek-flash`。
pub const DEEPSEEK_FLASH: &str = "deepseek-flash";

/// DeepSeek 现役模型：`deepseek-v4-pro`。
pub const DEEPSEEK_V4_PRO: &str = "deepseek-v4-pro";

/// DeepSeek 两个现役模型的上下文窗口。
const DEEPSEEK_CONTEXT_WINDOW: u32 = 1_048_576;

/// DeepSeek 两个现役模型的最大输出。
const DEEPSEEK_MAX_OUTPUT: u32 = 393_216;

/// 推理参数的注入风格。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ReasoningStyle {
    /// 不注入任何推理参数，交给端点自己决定。
    Passthrough,
    /// DeepSeek 风格：`thinking.type` 开关加 `reasoning_effort` 档位。
    DeepSeek,
}

/// 适配器配置。
#[derive(Debug, Clone)]
pub struct OpenAiCompatConfig {
    /// 提供方 id，同时是注册表的键。
    pub id: String,
    /// 端点根地址，不带结尾斜杠。
    pub base_url: String,
    /// API Key；本地端点（Ollama 等）可以不给。
    pub api_key: Option<String>,
    pub models: Vec<ModelSpec>,
    /// 补全路径。
    pub chat_path: String,
    /// 并入请求体的提供方专有字段。
    pub extra_body: Map<String, Value>,
    /// 是否回传 `reasoning_content`。
    pub send_reasoning_content: bool,
    pub reasoning_style: ReasoningStyle,
    /// 帧间空闲超时。
    ///
    /// 用它而不是整体请求超时：整体超时会把耗时较长的正常回答一起掐断，
    /// 而空闲超时只在服务端真的卡住时才触发。
    pub read_timeout: Duration,
    pub connect_timeout: Duration,
}

impl Default for OpenAiCompatConfig {
    fn default() -> Self {
        Self {
            id: "openai-compat".to_string(),
            base_url: String::new(),
            api_key: None,
            models: Vec::new(),
            chat_path: "/chat/completions".to_string(),
            extra_body: Map::new(),
            send_reasoning_content: false,
            reasoning_style: ReasoningStyle::Passthrough,
            read_timeout: Duration::from_secs(120),
            connect_timeout: Duration::from_secs(15),
        }
    }
}

impl OpenAiCompatConfig {
    /// 指向任意 OpenAI 兼容端点。
    pub fn new(base_url: impl Into<String>) -> Self {
        Self {
            base_url: base_url.into().trim_end_matches('/').to_string(),
            ..Self::default()
        }
    }

    /// DeepSeek 预设。
    ///
    /// 说明：`deepseek-chat` 与 `deepseek-reasoner` 已于 2026-07-24 停止提供，
    /// 请求旧名字虽然仍会返回 200，但会被改写为 `deepseek-flash`，因此这里只声明现役模型。
    /// thinking 默认开启，推理内容回传也必须一并打开。
    pub fn deepseek(api_key: impl Into<String>) -> Self {
        Self {
            id: "deepseek".to_string(),
            base_url: DEEPSEEK_BASE_URL.to_string(),
            api_key: Some(api_key.into()),
            models: vec![
                ModelSpec::new(DEEPSEEK_FLASH, DEEPSEEK_CONTEXT_WINDOW)
                    .with_max_output_tokens(DEEPSEEK_MAX_OUTPUT)
                    .with_tools()
                    .with_reasoning(),
                ModelSpec::new(DEEPSEEK_V4_PRO, DEEPSEEK_CONTEXT_WINDOW)
                    .with_max_output_tokens(DEEPSEEK_MAX_OUTPUT)
                    .with_tools()
                    .with_reasoning(),
            ],
            send_reasoning_content: true,
            reasoning_style: ReasoningStyle::DeepSeek,
            ..Self::default()
        }
    }

    /// 设置提供方 id。
    pub fn with_id(mut self, id: impl Into<String>) -> Self {
        self.id = id.into();
        self
    }

    /// 设置 API Key。
    pub fn with_api_key(mut self, api_key: impl Into<String>) -> Self {
        self.api_key = Some(api_key.into());
        self
    }

    /// 声明该端点可用的模型。
    pub fn with_models(mut self, models: Vec<ModelSpec>) -> Self {
        self.models = models;
        self
    }

    /// 并入提供方专有字段。
    pub fn with_extra_body(mut self, extra: Map<String, Value>) -> Self {
        self.extra_body = extra;
        self
    }
}

/// OpenAI 兼容提供方。
pub struct OpenAiCompatProvider {
    config: OpenAiCompatConfig,
    client: reqwest::Client,
}

impl OpenAiCompatProvider {
    pub fn new(config: OpenAiCompatConfig) -> Result<Self, ProviderError> {
        if config.base_url.trim().is_empty() {
            return Err(ProviderError::InvalidRequest(
                "base_url 不能为空".to_string(),
            ));
        }

        let client = reqwest::Client::builder()
            .connect_timeout(config.connect_timeout)
            .read_timeout(config.read_timeout)
            .build()
            .map_err(|err| ProviderError::Transport(format!("构造 HTTP 客户端失败：{err}")))?;

        Ok(Self { config, client })
    }

    /// DeepSeek 预设提供方。
    pub fn deepseek(api_key: impl Into<String>) -> Result<Self, ProviderError> {
        Self::new(OpenAiCompatConfig::deepseek(api_key))
    }

    pub fn config(&self) -> &OpenAiCompatConfig {
        &self.config
    }

    /// 补全端点地址。
    pub fn chat_url(&self) -> String {
        format!(
            "{}{}",
            self.config.base_url.trim_end_matches('/'),
            self.config.chat_path
        )
    }

    /// 组装请求体。
    fn build_body(&self, request: &ChatRequest) -> ChatCompletionRequest {
        let mut extra = self.config.extra_body.clone();
        apply_reasoning(&mut extra, self.config.reasoning_style, request.reasoning_effort);

        ChatCompletionRequest {
            model: request.model.clone(),
            messages: request
                .messages
                .iter()
                .map(|message| to_wire_message(message, self.config.send_reasoning_content))
                .collect(),
            stream: true,
            stream_options: Some(StreamOptions {
                include_usage: true,
            }),
            tools: to_wire_tools(&request.tools),
            temperature: request.temperature,
            max_tokens: request.max_tokens,
            extra,
        }
    }

    /// 把 HTTP 响应变成分片流。
    fn into_stream(&self, response: reqwest::Response, cancel: CancellationToken) -> ChatStream {
        let (sender, receiver) = mpsc::channel::<Result<StreamChunk, ProviderError>>(64);

        tokio::spawn(pump_frames(response, cancel, sender));

        // 不引入额外依赖，直接用 unfold 把接收端包装成 Stream
        Box::pin(futures::stream::unfold(
            receiver,
            |mut receiver| async move { receiver.recv().await.map(|item| (item, receiver)) },
        ))
    }
}

#[async_trait]
impl ChatProvider for OpenAiCompatProvider {
    fn id(&self) -> &str {
        &self.config.id
    }

    fn models(&self) -> &[ModelSpec] {
        &self.config.models
    }

    async fn stream(
        &self,
        request: ChatRequest,
        cancel: CancellationToken,
    ) -> Result<ChatStream, ProviderError> {
        request.validate()?;

        if cancel.is_cancelled() {
            return Err(ProviderError::Aborted);
        }

        let mut http_request = self
            .client
            .post(self.chat_url())
            .json(&self.build_body(&request));

        if let Some(api_key) = self.config.api_key.as_ref() {
            http_request = http_request.bearer_auth(api_key);
        }

        let response = http_request.send().await.map_err(map_http_error)?;

        let status = response.status();
        if !status.is_success() {
            let body = response.text().await.unwrap_or_default();
            return Err(classify_status(status.as_u16(), &error_detail(&body)));
        }

        Ok(self.into_stream(response, cancel))
    }
}

/// 按风格把推理强度注入请求体。
fn apply_reasoning(
    extra: &mut Map<String, Value>,
    style: ReasoningStyle,
    effort: Option<ReasoningEffort>,
) {
    if style != ReasoningStyle::DeepSeek {
        return;
    }

    let Some(effort) = effort else {
        // 未显式指定就沿用服务端默认（DeepSeek 默认开启 thinking，档位 high）
        return;
    };

    if effort == ReasoningEffort::Off {
        extra.insert(
            "thinking".to_string(),
            serde_json::json!({"type": "disabled"}),
        );
        extra.remove("reasoning_effort");
        return;
    }

    extra.insert(
        "thinking".to_string(),
        serde_json::json!({"type": "enabled"}),
    );
    extra.insert(
        "reasoning_effort".to_string(),
        Value::String(effort.as_str().to_string()),
    );
}

/// 读取 SSE 流并翻译成分片，直到 `[DONE]`、取消或连接结束。
async fn pump_frames(
    response: reqwest::Response,
    cancel: CancellationToken,
    sender: mpsc::Sender<Result<StreamChunk, ProviderError>>,
) {
    let mut decoder = SseDecoder::new();
    let mut bytes = response.bytes_stream();
    let mut saw_finish = false;
    let mut saw_done = false;

    loop {
        let item = tokio::select! {
            biased;

            _ = cancel.cancelled() => {
                let _ = sender.send(Err(ProviderError::Aborted)).await;
                return;
            }
            item = bytes.next() => item,
        };

        let Some(item) = item else {
            break;
        };

        let bytes = match item {
            Ok(bytes) => bytes,
            Err(err) => {
                let _ = sender.send(Err(map_http_error(err))).await;
                return;
            }
        };

        let text = String::from_utf8_lossy(&bytes);

        for event in decoder.push(&text) {
            match translate_frame(&event.data) {
                Ok(FrameOutcome::Done) => {
                    saw_done = true;
                    break;
                }
                Ok(FrameOutcome::Chunks(chunks)) => {
                    for chunk in chunks {
                        if chunk.is_finish() {
                            saw_finish = true;
                        }

                        if sender.send(Ok(chunk)).await.is_err() {
                            return;
                        }
                    }
                }
                Err(err) => {
                    let _ = sender.send(Err(err)).await;
                    return;
                }
            }
        }

        if saw_done {
            break;
        }
    }

    // 少数服务端不发最后一个空行
    if !saw_done
        && let Some(event) = decoder.finish()
        && let Ok(FrameOutcome::Chunks(chunks)) = translate_frame(&event.data)
    {
        for chunk in chunks {
            if chunk.is_finish() {
                saw_finish = true;
            }

            if sender.send(Ok(chunk)).await.is_err() {
                return;
            }
        }
    }

    // 收到 [DONE] 才算正常收尾；此时若服务端没给结束原因，补一个 stop，
    // 保证上层拿到的一定是「以 Finish 结尾」的流。连接被掐断则不补，交由上层报流提前关闭。
    if saw_done && !saw_finish {
        let _ = sender.send(Ok(StreamChunk::Finish(FinishReason::Stop))).await;
    }
}

/// 把 reqwest 的错误映射成稳定的失败分类。
fn map_http_error(err: reqwest::Error) -> ProviderError {
    if err.is_timeout() {
        return ProviderError::Timeout(err.to_string());
    }

    ProviderError::Transport(err.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::message::Message;
    use crate::tool::ToolSpec;

    fn provider() -> OpenAiCompatProvider {
        OpenAiCompatProvider::deepseek("sk-test").unwrap()
    }

    #[test]
    fn builds_chat_url_without_double_slash() {
        let provider = OpenAiCompatProvider::new(
            OpenAiCompatConfig::new("https://api.deepseek.com/v1/").with_id("x"),
        )
        .unwrap();

        assert_eq!(
            provider.chat_url(),
            "https://api.deepseek.com/v1/chat/completions"
        );
    }

    #[test]
    fn rejects_empty_base_url() {
        let Err(err) = OpenAiCompatProvider::new(OpenAiCompatConfig::default()) else {
            panic!("空 base_url 应当被拒绝");
        };

        assert_eq!(err.code(), "INVALID_REQUEST");
    }

    #[test]
    fn deepseek_preset_declares_live_models() {
        let provider = provider();
        let ids: Vec<&str> = provider.models().iter().map(|spec| spec.id.as_str()).collect();

        assert_eq!(ids, vec![DEEPSEEK_FLASH, DEEPSEEK_V4_PRO]);
        assert!(provider.supports_model(DEEPSEEK_FLASH));
        // 旧名字已停止提供，不应作为声明模型出现
        assert!(!provider.supports_model("deepseek-reasoner"));
    }

    #[test]
    fn body_requests_usage_and_tools() {
        let request = ChatRequest::new(DEEPSEEK_FLASH, vec![Message::user("你好")])
            .with_tools(vec![ToolSpec::without_parameters("now", "当前时间")]);

        let body = provider().build_body(&request);
        let json = serde_json::to_value(&body).unwrap();

        assert_eq!(json["stream"], true);
        assert_eq!(json["stream_options"]["include_usage"], true);
        assert_eq!(json["tools"][0]["function"]["name"], "now");
        assert_eq!(json["messages"][0]["role"], "user");
    }

    #[test]
    fn body_injects_deepseek_thinking_parameters() {
        let request = ChatRequest::new(DEEPSEEK_FLASH, vec![Message::user("你好")])
            .with_reasoning_effort(ReasoningEffort::Max);

        let json = serde_json::to_value(provider().build_body(&request)).unwrap();

        assert_eq!(json["thinking"]["type"], "enabled");
        assert_eq!(json["reasoning_effort"], "max");
    }

    #[test]
    fn off_effort_disables_thinking() {
        let request = ChatRequest::new(DEEPSEEK_FLASH, vec![Message::user("你好")])
            .with_reasoning_effort(ReasoningEffort::Off);

        let json = serde_json::to_value(provider().build_body(&request)).unwrap();

        assert_eq!(json["thinking"]["type"], "disabled");
        assert!(json.get("reasoning_effort").is_none());
    }

    #[test]
    fn passthrough_style_adds_nothing() {
        let config = OpenAiCompatConfig::new("http://127.0.0.1:11434/v1").with_id("ollama");
        let provider = OpenAiCompatProvider::new(config).unwrap();
        let request = ChatRequest::new("llama3", vec![Message::user("你好")])
            .with_reasoning_effort(ReasoningEffort::High);

        let json = serde_json::to_value(provider.build_body(&request)).unwrap();

        assert!(json.get("thinking").is_none());
        assert!(json.get("reasoning_effort").is_none());
    }

    #[test]
    fn deepseek_preset_round_trips_reasoning_content() {
        let request = ChatRequest::new(
            DEEPSEEK_FLASH,
            vec![Message::assistant("答案").with_reasoning("推理过程")],
        );

        let json = serde_json::to_value(provider().build_body(&request)).unwrap();
        assert_eq!(json["messages"][0]["reasoning_content"], "推理过程");
    }

    #[tokio::test]
    async fn streaming_requires_validation_before_network() {
        // 模型名为空时必须在发请求之前失败
        let request = ChatRequest::new("", vec![Message::user("你好")]);

        let Err(err) = provider()
            .stream(request, CancellationToken::new())
            .await
        else {
            panic!("空模型名应当被拒绝");
        };

        assert_eq!(err.code(), "INVALID_REQUEST");
    }
}
