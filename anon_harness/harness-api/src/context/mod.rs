pub mod event;
pub mod history;
pub mod message;
pub mod session;

pub use history::History;
pub use message::{FunctionCall, ImageMediaType, ImagePart, Message, Role, ToolCall};
pub use session::{Session, SessionId};

/// 构造一条系统提示消息（人设、规则、当前环境）。
pub fn system(content: impl Into<String>) -> Message {
    Message::system(content)
}

/// 构造一条用户消息。
pub fn user(content: impl Into<String>) -> Message {
    Message::user(content)
}

/// 构造一条助手消息。
///
/// 从模型回复构造助手消息请走 `model::Reply` 的 `From` 实现 ——
/// 那条转换住在模型契约层（只有它同时认识 `Reply` 与 `Message`），
/// 免得每个调用方各抄一遍字段。
pub fn assistant(content: impl Into<String>) -> Message {
    Message::assistant(content)
}

/// 构造一条工具结果消息（与 [`ToolCall::id`] 配对）。
pub fn tool(call_id: impl Into<String>, content: impl Into<String>) -> Message {
    Message::tool(call_id, content)
}
