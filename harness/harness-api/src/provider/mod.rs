//! provider 契约与注册表。
//!
//! 这里**只有抽象**：调用模型的 trait、请求形状、模型能力与提供方注册表。
//! 具体实现在 `harness-core` 的 `provider` 模块（`openai/`、`deepseek.rs` 等），
//! 因此本层不依赖任何 HTTP/TLS 库——换提供方或换传输方式都不会波及契约。
//!
//! 开发者扩展模型的入口也是这里：实现 [`ChatProvider`] 就能接入新提供方，
//! 通过 [`ProviderRegistry`] 在运行时注册并按 id 取用。领域类型（消息、工具、分片）
//! 与协议无关，协议形状由各适配器自己持有。

use std::collections::HashMap;
use std::sync::Arc;

use async_trait::async_trait;
use tokio_util::sync::CancellationToken;

use crate::assembler::{AssistantTurn, collect_turn};
use crate::error::ProviderError;
use crate::message::Message;
use crate::stream::ChatStream;
use crate::tool::ToolSpec;

/// 模型的能力与限制。
#[derive(Debug, Clone, PartialEq)]
pub struct ModelSpec {
    /// 传给提供方的模型名，如 `deepseek-chat`。
    pub id: String,
    pub context_window: u32,
    pub max_output_tokens: Option<u32>,
    /// 是否支持 function calling。
    pub supports_tools: bool,
    /// 是否产出推理内容（thinking）。
    pub supports_reasoning: bool,
}

impl ModelSpec {
    pub fn new(id: impl Into<String>, context_window: u32) -> Self {
        Self {
            id: id.into(),
            context_window,
            max_output_tokens: None,
            supports_tools: false,
            supports_reasoning: false,
        }
    }

    pub fn with_max_output_tokens(mut self, tokens: u32) -> Self {
        self.max_output_tokens = Some(tokens);
        self
    }

    pub fn with_tools(mut self) -> Self {
        self.supports_tools = true;
        self
    }

    pub fn with_reasoning(mut self) -> Self {
        self.supports_reasoning = true;
        self
    }
}

/// 推理强度。
///
/// 语义由适配器翻译：DeepSeek 上 `Off` 对应 `thinking.type = "disabled"`，
/// 其余档位对应 `thinking.type = "enabled"` 加 `reasoning_effort`（其支持 low/high/max，
/// 默认 high）。适配器遇到自家不支持的档位应在发请求前失败，而不是静默降级。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ReasoningEffort {
    /// 关闭 thinking。
    Off,
    Low,
    High,
    Max,
}

impl ReasoningEffort {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Off => "off",
            Self::Low => "low",
            Self::High => "high",
            Self::Max => "max",
        }
    }
}

/// 一次流式补全请求。
#[derive(Debug, Clone)]
pub struct ChatRequest {
    pub model: String,
    pub messages: Vec<Message>,
    /// 提供给模型的工具；空表示这次不开放工具。
    pub tools: Vec<ToolSpec>,
    pub temperature: Option<f32>,
    pub max_tokens: Option<u32>,
    pub reasoning_effort: Option<ReasoningEffort>,
}

impl ChatRequest {
    pub fn new(model: impl Into<String>, messages: Vec<Message>) -> Self {
        Self {
            model: model.into(),
            messages,
            tools: Vec::new(),
            temperature: None,
            max_tokens: None,
            reasoning_effort: None,
        }
    }

    pub fn with_tools(mut self, tools: Vec<ToolSpec>) -> Self {
        self.tools = tools;
        self
    }

    pub fn with_temperature(mut self, temperature: f32) -> Self {
        self.temperature = Some(temperature);
        self
    }

    pub fn with_max_tokens(mut self, max_tokens: u32) -> Self {
        self.max_tokens = Some(max_tokens);
        self
    }

    pub fn with_reasoning_effort(mut self, effort: ReasoningEffort) -> Self {
        self.reasoning_effort = Some(effort);
        self
    }

    /// 发请求前的统一校验：模型名、消息、工具。
    pub fn validate(&self) -> Result<(), ProviderError> {
        if self.model.trim().is_empty() {
            return Err(ProviderError::InvalidRequest("模型名不能为空".to_string()));
        }

        if self.messages.is_empty() {
            return Err(ProviderError::InvalidRequest("消息列表不能为空".to_string()));
        }

        for message in &self.messages {
            message.validate()?;
        }

        let mut seen = std::collections::HashSet::new();
        for tool in &self.tools {
            tool.validate().map_err(ProviderError::InvalidRequest)?;

            if !seen.insert(tool.name.as_str()) {
                return Err(ProviderError::InvalidRequest(format!(
                    "工具名重复：{}",
                    tool.name
                )));
            }
        }

        if let Some(temperature) = self.temperature
            && !(0.0..=2.0).contains(&temperature)
        {
            return Err(ProviderError::InvalidRequest(format!(
                "temperature 必须在 0..=2 之间，当前为 {temperature}"
            )));
        }

        Ok(())
    }
}

/// 模型提供方。
///
/// 实现者只需要把自家协议翻译成 [`ChatStream`]，拼接与组装由 [`crate::assembler`] 负责。
#[async_trait]
pub trait ChatProvider: Send + Sync {
    /// 提供方标识，同时作为注册表的键，如 `deepseek`。
    fn id(&self) -> &str;

    /// 该提供方声明的模型清单，供注册表做模型路由与能力校验。
    fn models(&self) -> &[ModelSpec];

    /// 发起一次流式补全。
    ///
    /// 取消语义：`cancel` 被触发后应尽快停止读取并在流上产出 [`ProviderError::Aborted`]。
    async fn stream(
        &self,
        request: ChatRequest,
        cancel: CancellationToken,
    ) -> Result<ChatStream, ProviderError>;

    /// 非流式便捷入口：内部仍走流式实现，收齐后返回完整回合。
    async fn complete(&self, request: ChatRequest) -> Result<AssistantTurn, ProviderError> {
        let stream = self.stream(request, CancellationToken::new()).await?;
        collect_turn(stream).await
    }

    /// 该提供方是否声明了某个模型。
    fn supports_model(&self, model: &str) -> bool {
        self.models().iter().any(|spec| spec.id == model)
    }
}

/// 提供方注册表。
///
/// 注册表是路由的唯一权威：按 id 取用，或按模型名反查提供方。
#[derive(Default, Clone)]
pub struct ProviderRegistry {
    providers: HashMap<String, Arc<dyn ChatProvider>>,
}

impl ProviderRegistry {
    pub fn new() -> Self {
        Self::default()
    }

    /// 注册提供方；重复 id 会覆盖并返回被替换的实例。
    pub fn register(&mut self, provider: Arc<dyn ChatProvider>) -> Option<Arc<dyn ChatProvider>> {
        self.providers.insert(provider.id().to_string(), provider)
    }

    /// 链式注册，便于组装。
    pub fn with(mut self, provider: Arc<dyn ChatProvider>) -> Self {
        self.register(provider);
        self
    }

    pub fn get(&self, id: &str) -> Option<Arc<dyn ChatProvider>> {
        self.providers.get(id).cloned()
    }

    /// 按 id 取用，缺失时报错。
    pub fn require(&self, id: &str) -> Result<Arc<dyn ChatProvider>, ProviderError> {
        self.get(id).ok_or_else(|| {
            ProviderError::InvalidRequest(format!(
                "未注册的提供方 {id}；已注册：{}",
                self.ids().join(", ")
            ))
        })
    }

    /// 已注册的提供方 id（字典序，便于稳定输出）。
    pub fn ids(&self) -> Vec<String> {
        let mut ids: Vec<String> = self.providers.keys().cloned().collect();
        ids.sort();
        ids
    }

    /// 按模型名反查提供方。
    ///
    /// 多个提供方声明同名模型时命中 id 字典序最小者，保证结果稳定可复现。
    pub fn provider_for_model(&self, model: &str) -> Option<Arc<dyn ChatProvider>> {
        self.providers
            .iter()
            .filter(|(_, provider)| provider.supports_model(model))
            .min_by_key(|(id, _)| id.as_str())
            .map(|(_, provider)| Arc::clone(provider))
    }

    pub fn is_empty(&self) -> bool {
        self.providers.is_empty()
    }

    pub fn len(&self) -> usize {
        self.providers.len()
    }
}
