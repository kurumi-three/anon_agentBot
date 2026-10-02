//! 对话消息。

use serde::Serialize;

use crate::tool::ToolCall;

/// 消息角色。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Role {
    #[default]
    System,
    User,
    Assistant,
    Tool,
}

impl Role {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::System => "system",
            Self::User => "user",
            Self::Assistant => "assistant",
            Self::Tool => "tool",
        }
    }
}

/// 一条对话消息。
///
/// 四个角色的字段并不相同：`reasoning_content` 与 `tool_calls` 只属于 assistant，
/// `tool_call_id` 只属于 tool，因此全部可选、为空时不序列化。
#[derive(Debug, Clone, Default, Serialize)]
pub struct Message {
    pub role: Role,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub content: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
    /// assistant 专属：思考内容。带工具调用时**必须回传**，否则服务端 400。
    #[serde(skip_serializing_if = "Option::is_none")]
    pub reasoning_content: Option<String>,
    /// assistant 专属。
    #[serde(skip_serializing_if = "Option::is_none")]
    pub tool_calls: Option<Vec<ToolCall>>,
    /// tool 专属：回应的 tool_call id。
    #[serde(skip_serializing_if = "Option::is_none")]
    pub tool_call_id: Option<String>,
}

impl Message {
    pub fn system(content: impl Into<String>) -> Self {
        Self {
            role: Role::System,
            content: Some(content.into()),
            ..Self::default()
        }
    }

    pub fn user(content: impl Into<String>) -> Self {
        Self {
            role: Role::User,
            content: Some(content.into()),
            ..Self::default()
        }
    }

    /// 助手消息：文本、思考内容与工具调用都可为空，但至少要有一项。
    pub fn assistant(
        content: impl Into<String>,
        reasoning: Option<String>,
        tool_calls: Vec<ToolCall>,
    ) -> Self {
        let content = content.into();

        Self {
            role: Role::Assistant,
            content: (!content.is_empty()).then_some(content),
            reasoning_content: reasoning.filter(|reasoning| !reasoning.is_empty()),
            tool_calls: (!tool_calls.is_empty()).then_some(tool_calls),
            ..Self::default()
        }
    }

    /// 工具结果消息。
    pub fn tool(tool_call_id: impl Into<String>, content: impl Into<String>) -> Self {
        Self {
            role: Role::Tool,
            content: Some(content.into()),
            tool_call_id: Some(tool_call_id.into()),
            ..Self::default()
        }
    }

    /// 该消息携带的全部工具调用 id。
    pub fn called_ids(&self) -> impl Iterator<Item = &str> {
        self.tool_calls
            .iter()
            .flatten()
            .map(|call| call.id.as_str())
    }
}
