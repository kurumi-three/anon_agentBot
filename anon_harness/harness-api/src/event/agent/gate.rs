//! 工具门禁：模型请求执行工具，**执行前**发出的事件。
//!
//! 循环本身不认识权限与门禁：权限插件挂 [`ToolCallRequested`] 的监听器做拦截，
//! 拦截的后果经由工具结果回到模型（见 [`ToolResult`](crate::context::event::ToolResult)）。

use crate::agent::{StepId, TurnId};
use crate::context::message::ToolCall;
use crate::event::Cancelled;
use crate::impl_event;

/// 模型请求执行一次工具，**执行前**发出。
///
/// **可取消**：这是权限与门禁的拦截点。取消只是标记，后果由触发方定 ——
/// 按纪律，被拒的工具不终止轮，只作为带反馈的结果回到模型。
pub struct ToolCallRequested {
    /// 轮号。
    pub turn: TurnId,
    /// 步号。
    pub step: StepId,
    /// 模型给出的调用（含原始 JSON 参数，不解析）。
    pub call: ToolCall,
    cancelled: Cancelled,
}

impl ToolCallRequested {
    /// 与事件日志 kind 对齐的名字（给人看的，**不参与事件标识**）。
    pub const KIND: &'static str = "tool/call";

    /// 第 `turn` 轮第 `step` 步请求执行 `call`。
    pub fn new(turn: TurnId, step: StepId, call: ToolCall) -> Self {
        Self {
            turn,
            step,
            call,
            cancelled: Cancelled::default(),
        }
    }
}

impl_event!(ToolCallRequested, cancellable);
