//! 上下文事件：消息进出上下文时发出的事。
//!
//! 这三个事件是**观察型**的（不可取消）—— 内容已经产生，能做的只有看、记与渲染。
//! 它们描述的是"上下文里多了什么"，所以定义在上下文模块；分发机制仍在
//! [`crate::event`]（监听、取消位、`impl_event!` 都由那边提供）。
//!
//! 事件标识由类型全路径派生，因此把类型搬到本模块会**改变标识字符串**
//! （`harness_api::context::event::AssistantMessage`）：跨 dylib 的插件请一律用
//! `EventId::of::<T>()` 求标识，不要硬编码字符串。

use crate::agent::{StepId, TurnId, Usage};
use crate::context::message::{Message, ToolCall};
use crate::impl_event;

/// 用户消息进入上下文。
pub struct UserMessage {
    /// 轮号。
    pub turn: TurnId,
    /// 消息本体（`role` 为 `user`）。
    pub message: Message,
}

impl UserMessage {
    /// 与事件日志 kind 对齐的名字。
    pub const KIND: &'static str = "user/message";

    /// 第 `turn` 轮收到一条用户消息。
    pub fn new(turn: TurnId, message: Message) -> Self {
        Self { turn, message }
    }
}

impl_event!(UserMessage);

/// 助手回合就绪：正文、推理内容与工具调用都在 [`Message`] 里，并且已经写回上下文。
///
/// 流式增量**不走事件** —— 那是高频数据，走 channel；能到这里的是 settle 之后的完整消息。
pub struct AssistantMessage {
    /// 轮号。
    pub turn: TurnId,
    /// 步号（单步场景固定为 1）。
    pub step: StepId,
    /// 消息本体（`role` 为 `assistant`）。
    pub message: Message,
    /// 本步用量（provider 没给就是 `None`）。
    pub usage: Option<Usage>,
}

impl AssistantMessage {
    /// 与事件日志 kind 对齐的名字。
    pub const KIND: &'static str = "assistant/message";

    /// 第 `turn` 轮第 `step` 步的助手消息。
    pub fn new(turn: TurnId, step: StepId, message: Message) -> Self {
        Self {
            turn,
            step,
            message,
            usage: None,
        }
    }

    /// 补上本步用量。
    pub fn with_usage(mut self, usage: Usage) -> Self {
        self.usage = Some(usage);
        self
    }
}

impl_event!(AssistantMessage);

/// 一次工具执行的结果。
///
/// 被拒的工具**不终止轮**：拒绝理由以 `is_error = true` 的结果回到模型，由模型自行改道。
pub struct ToolResult {
    /// 轮号。
    pub turn: TurnId,
    /// 步号。
    pub step: StepId,
    /// 与 [`ToolCall::id`] 配对的调用 id。
    pub call_id: String,
    /// 工具名。
    pub name: String,
    /// 结果正文（失败时是错误说明）。
    pub content: String,
    /// 是否失败。
    pub is_error: bool,
}

impl ToolResult {
    /// 与事件日志 kind 对齐的名字。
    pub const KIND: &'static str = "tool/result";

    /// 成功结果。
    pub fn ok(turn: TurnId, step: StepId, call: &ToolCall, content: impl Into<String>) -> Self {
        Self::build(turn, step, call, content, false)
    }

    /// 失败结果（工具抛错、被拒、参数非法等）。
    pub fn failed(turn: TurnId, step: StepId, call: &ToolCall, content: impl Into<String>) -> Self {
        Self::build(turn, step, call, content, true)
    }

    fn build(
        turn: TurnId,
        step: StepId,
        call: &ToolCall,
        content: impl Into<String>,
        is_error: bool,
    ) -> Self {
        Self {
            turn,
            step,
            call_id: call.id.clone(),
            name: call.function.name.clone(),
            content: content.into(),
            is_error,
        }
    }
}

impl_event!(ToolResult);
