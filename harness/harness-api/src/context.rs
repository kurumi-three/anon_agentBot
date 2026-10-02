//! 上下文扩展接口。
//!
//! 插件通过这两个接口参与上下文装配，**不需要依赖 `harness-core`**：
//!
//! - [`ContextSource`]：贡献文本片段（时间、工作区、项目指令、检索结果……）；
//! - [`ToolSource`]：贡献工具声明，构成工具目录的一部分。
//!
//! 这里只约定「怎么取」，不约定「怎么加载」——插件的发现、启用、配置与生命周期
//! 由调用方决定。

use crate::message::Message;
use crate::service::Service;
use crate::tool::{Tool, ToolCall};

/// 一段上下文片段。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ContextFragment {
    /// 来源标识，便于排错。
    pub source: String,
    /// 小节标题。
    pub title: String,
    /// 正文。
    pub body: String,
}

impl ContextFragment {
    pub fn new(
        source: impl Into<String>,
        title: impl Into<String>,
        body: impl Into<String>,
    ) -> Self {
        Self {
            source: source.into(),
            title: title.into(),
            body: body.into(),
        }
    }

    /// 正文是否为空（空片段不参与注入）。
    pub fn is_empty(&self) -> bool {
        self.body.trim().is_empty()
    }

    /// 渲染成 Markdown 小节。
    pub fn render(&self) -> String {
        format!("## {}\n{}", self.title, self.body.trim_end())
    }
}

/// 上下文来源（开放接口）。
///
/// 两条约定：
///
/// 1. `collect` 在每次请求前调用，实现要保持快速，不要做长耗时 IO；
/// 2. **拿不到内容就返回空**——少一段上下文不该让整次请求失败，更不要 panic。
pub trait ContextSource: Send + Sync {
    /// 来源标识。
    fn name(&self) -> &str;

    /// 采集片段，顺序即注入顺序。
    fn collect(&self) -> Vec<ContextFragment>;
}

/// 工具来源（开放接口）：向模型声明可用工具。
pub trait ToolSource: Send + Sync {
    /// 来源标识。
    fn name(&self) -> &str;

    /// 该来源提供的工具声明。
    fn tools(&self) -> Vec<Tool>;
}

/// 上下文服务（开放接口）。
///
/// 契约层只约定「怎么用」，不约定「怎么存」：
///
/// - 实现以 `Arc<dyn ContextService>` 共享，所以方法取 `&self`，可变状态由实现自己保护
///   （默认实现用 `Mutex`）；
/// - 插件实现它并注册进 [`Services`](crate::Services)，即可**整体替换**默认的上下文管理——
///   历史策略、注入方式、裁剪规则全由实现决定。
///
/// 只想贡献一段上下文或几个工具时，不必替换整个服务，实现 [`ContextSource`] /
/// [`ToolSource`] 注册进默认实现即可。
pub trait ContextService: Service {
    /// 组装本轮要发送的消息：系统提示 + 注入内容 + 对话历史。
    fn build_messages(&self) -> Vec<Message>;

    /// 本轮要声明的工具；没有则返回 `None`。
    fn tools(&self) -> Option<Vec<Tool>>;

    /// 记录一条用户输入。
    fn push_user(&self, content: String);

    /// 记录一个助手回合（含思考内容与工具调用）。
    fn push_assistant(
        &self,
        content: String,
        reasoning: Option<String>,
        tool_calls: Vec<ToolCall>,
    );

    /// 回填工具执行结果；返回 `false` 表示找不到对应的调用。
    fn push_tool_result(&self, call_id: &str, content: String) -> bool;
}

/// 消息组装器。
///
/// 产出顺序固定：固定系统消息 → 注入内容（合成一条系统消息）→ 对话历史。
/// 放在契约层，是因为插件自己的 [`ContextService`] 实现也需要同样的产出格式。
#[derive(Debug, Default, Clone)]
pub struct ContextBuilder {
    system: Option<String>,
    fragments: Vec<ContextFragment>,
    history: Vec<Message>,
}

impl ContextBuilder {
    pub fn new() -> Self {
        Self::default()
    }

    /// 固定系统消息；空白内容视为未设置。
    pub fn system(mut self, system: impl Into<String>) -> Self {
        self.system = Some(system.into());
        self
    }

    /// 注入内容；空片段会被忽略。
    pub fn fragments(mut self, fragments: Vec<ContextFragment>) -> Self {
        self.fragments = fragments;
        self
    }

    /// 对话历史。
    pub fn history(mut self, history: Vec<Message>) -> Self {
        self.history = history;
        self
    }

    /// 组装成最终要发送的消息序列。
    pub fn build(self) -> Vec<Message> {
        let mut messages = Vec::with_capacity(self.history.len() + 2);

        if let Some(system) = self.system.as_ref()
            && !system.trim().is_empty()
        {
            messages.push(Message::system(system.clone()));
        }

        let injected: Vec<String> = self
            .fragments
            .iter()
            .filter(|fragment| !fragment.is_empty())
            .map(ContextFragment::render)
            .collect();

        if !injected.is_empty() {
            messages.push(Message::system(injected.join("\n\n")));
        }

        messages.extend(self.history);
        messages
    }
}
