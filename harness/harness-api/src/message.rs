//! 提供方无关的对话消息。
//!
//! 首版内容只支持纯文本；多模态（图片、文件引用）在需要时以内容块枚举扩展，
//! 扩展点集中在 `Message::content` 的表示上，适配器负责投影成各自协议的形状。

use crate::error::ProviderError;
use crate::tool::{ToolCall, ToolResult};

/// 消息角色。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Role {
    System,
    User,
    Assistant,
    Tool,
}

impl Role {
    /// 各协议通用的角色字符串。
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
#[derive(Debug, Clone, PartialEq)]
pub struct Message {
    pub role: Role,
    pub content: String,
    /// 推理内容（thinking）。
    ///
    /// 只要助手回合携带了工具调用，**下一轮请求必须把推理内容原样回传**：
    /// DeepSeek 在 thinking 模式下缺字段会直接拒绝请求，报
    /// `Missing reasoning_content field in the assistant message at message index N`。
    pub reasoning: Option<String>,
    /// 助手消息携带的工具调用；其他角色始终为空。
    pub tool_calls: Vec<ToolCall>,
    /// 工具消息回应的调用 id；其他角色为 `None`。
    pub tool_call_id: Option<String>,
}

impl Message {
    /// 系统提示词。
    pub fn system(content: impl Into<String>) -> Self {
        Self::text(Role::System, content)
    }

    /// 用户输入。
    pub fn user(content: impl Into<String>) -> Self {
        Self::text(Role::User, content)
    }

    /// 纯文本的助手回复。
    pub fn assistant(content: impl Into<String>) -> Self {
        Self::text(Role::Assistant, content)
    }

    /// 只请求工具调用的助手消息（content 允许为空）。
    pub fn assistant_tool_calls(tool_calls: Vec<ToolCall>) -> Self {
        Self {
            role: Role::Assistant,
            content: String::new(),
            reasoning: None,
            tool_calls,
            tool_call_id: None,
        }
    }

    /// 工具执行结果的回传消息。
    pub fn tool_result(result: ToolResult) -> Self {
        let content = if result.is_error {
            format!("工具执行失败：{}", result.content)
        } else {
            result.content
        };

        Self {
            role: Role::Tool,
            content,
            reasoning: None,
            tool_calls: Vec::new(),
            tool_call_id: Some(result.tool_call_id),
        }
    }

    /// 带上推理内容（仅在需要回传 thinking 的助手消息上使用）。
    pub fn with_reasoning(mut self, reasoning: impl Into<String>) -> Self {
        self.reasoning = Some(reasoning.into());
        self
    }

    fn text(role: Role, content: impl Into<String>) -> Self {
        Self {
            role,
            content: content.into(),
            reasoning: None,
            tool_calls: Vec::new(),
            tool_call_id: None,
        }
    }

    /// 校验消息是否满足所属角色的协议要求。
    ///
    /// 在发请求前统一校验，避免把明显不合法的历史发给提供方后拿回一个笼统的 400。
    pub fn validate(&self) -> Result<(), ProviderError> {
        match self.role {
            Role::Assistant => {
                if self.content.trim().is_empty() && self.tool_calls.is_empty() {
                    return Err(ProviderError::InvalidRequest(
                        "助手消息必须包含内容或工具调用".to_string(),
                    ));
                }
            }
            Role::Tool => {
                if self.tool_call_id.as_deref().unwrap_or("").trim().is_empty() {
                    return Err(ProviderError::InvalidRequest(
                        "工具消息必须带 tool_call_id".to_string(),
                    ));
                }
            }
            Role::System | Role::User => {}
        }

        if !self.tool_calls.is_empty() && self.role != Role::Assistant {
            return Err(ProviderError::InvalidRequest(format!(
                "只有助手消息可以携带工具调用，当前角色为 {}",
                self.role.as_str()
            )));
        }

        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn text_constructors_fill_only_content() {
        let msg = Message::user("你好");
        assert_eq!(msg.role, Role::User);
        assert_eq!(msg.content, "你好");
        assert!(msg.reasoning.is_none());
        assert!(msg.tool_calls.is_empty());
        assert!(msg.tool_call_id.is_none());
    }

    #[test]
    fn validate_rejects_empty_assistant_message() {
        let msg = Message {
            role: Role::Assistant,
            content: "   ".to_string(),
            reasoning: None,
            tool_calls: Vec::new(),
            tool_call_id: None,
        };
        assert!(msg.validate().is_err());
    }

    #[test]
    fn validate_accepts_tool_calls_without_content() {
        let msg = Message::assistant_tool_calls(vec![ToolCall::new("call_1", "now", "{}")]);
        assert!(msg.validate().is_ok());
    }

    #[test]
    fn validate_requires_tool_call_id_for_tool_role() {
        let msg = Message {
            role: Role::Tool,
            content: "结果".to_string(),
            reasoning: None,
            tool_calls: Vec::new(),
            tool_call_id: None,
        };
        assert!(msg.validate().is_err());
    }

    #[test]
    fn tool_result_marks_errors_for_the_model() {
        let msg = Message::tool_result(ToolResult::error("call_1", "磁盘写入失败"));
        assert_eq!(msg.tool_call_id.as_deref(), Some("call_1"));
        assert!(msg.content.starts_with("工具执行失败"));
    }

    #[test]
    fn validate_rejects_tool_calls_on_non_assistant_role() {
        let msg = Message {
            role: Role::User,
            content: "你好".to_string(),
            reasoning: None,
            tool_calls: vec![ToolCall::new("call_1", "now", "{}")],
            tool_call_id: None,
        };
        assert!(msg.validate().is_err());
    }

    #[test]
    fn with_reasoning_marks_thinking_payload() {
        let msg = Message::assistant("答案").with_reasoning("推理过程");
        assert_eq!(msg.reasoning.as_deref(), Some("推理过程"));
    }
}
