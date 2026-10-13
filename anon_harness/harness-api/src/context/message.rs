//! DeepSeek Chat Completions 的消息类型。
//!
//! 字段与官方 wire 格式一一对应：四种角色（system / user / assistant / tool）共用一套字段，
//! 只是有些字段只对特定角色有意义（`tool_calls` 只出现在 assistant，`tool_call_id` 只在 tool）。
//!
//! 两条约定（来自 DeepSeek 实测）：
//!
//! 1. `tool_calls[].function.arguments` 保持**原始 JSON 字符串**，流出期间不解析；
//! 2. thinking 模式下 `reasoning_content` 随助手回合一起保留，**带工具时必须回传**。

/// 消息角色。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Role {
    System,
    User,
    Assistant,
    Tool,
}

impl Role {
    /// wire 格式里的角色名。
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::System => "system",
            Self::User => "user",
            Self::Assistant => "assistant",
            Self::Tool => "tool",
        }
    }
}

/// 一条消息。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Message {
    /// 角色。
    pub role: Role,
    /// 正文；assistant 只发起工具调用时可以为空。
    pub content: Option<String>,
    /// 可选的参与者名字，用于区分同一角色下的不同参与者。
    pub name: Option<String>,
    /// thinking 模式的推理内容（assistant 专有）。
    pub reasoning_content: Option<String>,
    /// 模型发起的工具调用（assistant 专有）。
    pub tool_calls: Vec<ToolCall>,
    /// 本次工具结果回应的调用 id（tool 专有），与 [`ToolCall::id`] 配对。
    pub tool_call_id: Option<String>,
}

impl Message {
    /// 系统提示。
    pub fn system(content: impl Into<String>) -> Self {
        Self::text(Role::System, content)
    }

    /// 用户消息。
    pub fn user(content: impl Into<String>) -> Self {
        Self::text(Role::User, content)
    }

    /// 助手的普通回答。
    pub fn assistant(content: impl Into<String>) -> Self {
        Self::text(Role::Assistant, content)
    }

    /// 助手发起的工具调用回合（正文与推理内容由调用方按需补充）。
    pub fn assistant_tool_calls(tool_calls: Vec<ToolCall>) -> Self {
        Self {
            role: Role::Assistant,
            content: None,
            name: None,
            reasoning_content: None,
            tool_calls,
            tool_call_id: None,
        }
    }

    /// 工具执行结果。
    pub fn tool(tool_call_id: impl Into<String>, content: impl Into<String>) -> Self {
        Self {
            role: Role::Tool,
            content: Some(content.into()),
            name: None,
            reasoning_content: None,
            tool_calls: Vec::new(),
            tool_call_id: Some(tool_call_id.into()),
        }
    }

    /// 正文是否非空（只调工具的助手回合就是空的）。
    pub fn has_content(&self) -> bool {
        self.content
            .as_ref()
            .is_some_and(|content| !content.trim().is_empty())
    }

    /// 是否是工具调用回合。
    pub fn is_tool_call(&self) -> bool {
        !self.tool_calls.is_empty()
    }

    fn text(role: Role, content: impl Into<String>) -> Self {
        Self {
            role,
            content: Some(content.into()),
            name: None,
            reasoning_content: None,
            tool_calls: Vec::new(),
            tool_call_id: None,
        }
    }
}

/// 一次工具调用。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ToolCall {
    /// 调用 id：后续 tool 消息用它配对。
    pub id: String,
    /// 被调用的函数。
    pub function: FunctionCall,
}

impl ToolCall {
    pub fn new(
        id: impl Into<String>,
        name: impl Into<String>,
        arguments: impl Into<String>,
    ) -> Self {
        Self {
            id: id.into(),
            function: FunctionCall::new(name, arguments),
        }
    }
}

/// 函数调用：函数名 + 原始 JSON 参数。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FunctionCall {
    /// 函数名。
    pub name: String,
    /// 原始 JSON 字符串，不做解析。
    pub arguments: String,
}

impl FunctionCall {
    pub fn new(name: impl Into<String>, arguments: impl Into<String>) -> Self {
        Self {
            name: name.into(),
            arguments: arguments.into(),
        }
    }
}
