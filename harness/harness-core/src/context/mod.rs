//! 上下文服务的默认实现。
//!
//! `ContextService` 以 `Arc<dyn ...>` 共享，所以可变状态放在 [`Mutex`] 里，
//! 对外方法一律取 `&self`。请求体的 `messages` 与 `tools` 都由这里产出。
//!
//! 两级扩展点：
//!
//! - 细粒度：实现 [`ContextSource`] / [`ToolSource`]，用
//!   [`register_source`](DefaultContext::register_source) /
//!   [`register_tool_source`](DefaultContext::register_tool_source) 挂上，贡献片段或工具；
//! - 粗粒度：自己实现 `ContextService`，注册进 `Services` 整体替换本实现。

pub mod sources;

use std::sync::{Mutex, MutexGuard};

use harness_api::{
    ContextBuilder, ContextFragment, ContextService, ContextSource, Message, Service, Tool,
    ToolCall, ToolSource,
};

/// 工具目录：只保存声明，不负责执行。
#[derive(Debug, Default, Clone)]
struct ToolCatalog {
    tools: Vec<Tool>,
}

impl ToolCatalog {
    /// 注册工具；同名工具会被替换。
    fn register(&mut self, tool: Tool) {
        self.tools.retain(|existing| existing.name() != tool.name());
        self.tools.push(tool);
    }

    fn names(&self) -> Vec<String> {
        self.tools
            .iter()
            .map(|tool| tool.name().to_string())
            .collect()
    }

    /// 转成请求参数；目录为空时返回 `None`，请求里就不带 `tools` 字段。
    fn as_request_tools(&self) -> Option<Vec<Tool>> {
        (!self.tools.is_empty()).then(|| self.tools.clone())
    }
}

/// 服务内部状态。
#[derive(Default)]
struct State {
    /// 来源采集到的片段（`build_messages` 时重建）。
    fragments: Vec<ContextFragment>,
    /// 对话历史：user / assistant / tool。
    messages: Vec<Message>,
    tools: ToolCatalog,
}

/// 默认上下文服务。
#[derive(Default)]
pub struct DefaultContext {
    /// 固定系统消息。
    system: Option<String>,
    state: Mutex<State>,
    sources: Vec<Box<dyn ContextSource>>,
    tool_sources: Vec<Box<dyn ToolSource>>,
}

impl DefaultContext {
    pub fn new() -> Self {
        Self::default()
    }

    /// 建一个带固定系统消息的上下文服务。
    pub fn with_system(system: impl Into<String>) -> Self {
        Self {
            system: Some(system.into()),
            ..Self::default()
        }
    }

    /// 挂一个上下文来源。
    pub fn register_source(&mut self, source: impl ContextSource + 'static) -> &mut Self {
        self.sources.push(Box::new(source));
        self
    }

    /// 挂一个工具来源。
    pub fn register_tool_source(&mut self, source: impl ToolSource + 'static) -> &mut Self {
        self.tool_sources.push(Box::new(source));
        self
    }

    /// 直接注册单个工具。
    pub fn register_tool(&mut self, tool: Tool) -> &mut Self {
        self.lock().tools.register(tool);
        self
    }

    /// 立刻采集一次片段并缓存。
    ///
    /// `build_messages` 每次都会自动采集，所以只有想提前看到结果时才需要显式调用。
    pub fn refresh(&self) {
        let fragments = self.collect_fragments();
        self.lock().fragments = fragments;
    }

    /// 已注册的来源名。
    pub fn source_names(&self) -> Vec<&str> {
        self.sources.iter().map(|source| source.name()).collect()
    }

    /// 已缓存的片段数。
    pub fn fragment_count(&self) -> usize {
        self.lock().fragments.len()
    }

    /// 当前工具目录里的工具名。
    pub fn tool_names(&self) -> Vec<String> {
        self.lock().tools.names()
    }

    /// 对话历史条数（不含系统消息与注入内容）。
    pub fn history_len(&self) -> usize {
        self.lock().messages.len()
    }

    /// 取内部状态；锁中毒时沿用内部数据，不让一次 panic 拖垮整个会话。
    fn lock(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(|err| err.into_inner())
    }

    /// 依次采集所有来源。
    fn collect_fragments(&self) -> Vec<ContextFragment> {
        let mut fragments = Vec::new();

        for source in &self.sources {
            fragments.extend(source.collect());
        }

        fragments
    }
}

// Rust 不会因为实现了子 trait 就自动实现父 trait，所以这里显式声明一次。
impl Service for DefaultContext {}

impl ContextService for DefaultContext {
    fn build_messages(&self) -> Vec<Message> {
        let fragments = self.collect_fragments();

        let mut builder = ContextBuilder::new();
        if let Some(system) = self.system.as_ref() {
            builder = builder.system(system.clone());
        }

        let history = {
            let mut state = self.lock();
            state.fragments = fragments.clone();
            state.messages.clone()
        };

        builder.fragments(fragments).history(history).build()
    }

    fn tools(&self) -> Option<Vec<Tool>> {
        let mut state = self.lock();

        // 工具来源每次都可能给出不同结果，按名并入目录（同名替换）
        let mut tools = Vec::new();
        for source in &self.tool_sources {
            tools.extend(source.tools());
        }

        for tool in tools {
            state.tools.register(tool);
        }

        state.tools.as_request_tools()
    }

    fn push_user(&self, content: String) {
        self.lock().messages.push(Message::user(content));
    }

    fn push_assistant(
        &self,
        content: String,
        reasoning: Option<String>,
        tool_calls: Vec<ToolCall>,
    ) {
        self.lock()
            .messages
            .push(Message::assistant(content, reasoning, tool_calls));
    }

    fn push_tool_result(&self, call_id: &str, content: String) -> bool {
        let mut state = self.lock();

        if !has_pending_call(&state.messages, call_id) {
            return false;
        }

        state.messages.push(Message::tool(call_id, content));
        true
    }
}

/// 历史里是否存在这条尚未回填的工具调用。
///
/// 没有对应调用的工具结果发出去必被服务端拒，所以这里先挡住。
fn has_pending_call(messages: &[Message], call_id: &str) -> bool {
    let called = messages
        .iter()
        .any(|message| message.called_ids().any(|id| id == call_id));

    if !called {
        return false;
    }

    let answered = messages
        .iter()
        .any(|message| message.tool_call_id.as_deref() == Some(call_id));

    !answered
}
