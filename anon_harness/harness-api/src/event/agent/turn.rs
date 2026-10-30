//! 轮与步的边界事件。
//!
//! 一次 turn 的骨架：`TurnStart` →（`StepStart` → （工具调用与结果）→ `StepEnd`）× N → `TurnEnd`。
//! 配上消息事件（[`crate::context::event`]）就能把一轮的完整过程还原出来。

use crate::agent::{AbortCause, StepId, StepOutcome, TurnEndReason, TurnId, Usage};
use crate::event::Cancelled;
use crate::impl_event;

/// 轮开始：输入已认领，模型还没被调用。
///
/// **可取消**：置位后按纪律应以 [`TurnEndReason::Blocked`] 收尾 ——
/// 取消只是标在事件上的状态，"取消之后怎么办"由触发方负责。
pub struct TurnStart {
    /// 轮号。
    pub turn: TurnId,
    cancelled: Cancelled,
}

impl TurnStart {
    /// 与事件日志 kind 对齐的名字（给人看的，**不参与事件标识**）。
    pub const KIND: &'static str = "turn/start";

    /// 第 `turn` 轮开始。
    pub fn new(turn: TurnId) -> Self {
        Self {
            turn,
            cancelled: Cancelled::default(),
        }
    }
}

impl_event!(TurnStart, cancellable);

/// 步开始：这一步的消息已组装好，模型即将被调用。
///
/// **可取消**：置位对应 [`StepOutcome::Blocked`]（权限、门禁否决）。
pub struct StepStart {
    /// 轮号。
    pub turn: TurnId,
    /// 步号（轮内从 1 开始）。
    pub step: StepId,
    cancelled: Cancelled,
}

impl StepStart {
    /// 与事件日志 kind 对齐的名字。
    pub const KIND: &'static str = "step/start";

    /// 第 `turn` 轮的第 `step` 步开始。
    pub fn new(turn: TurnId, step: StepId) -> Self {
        Self {
            turn,
            step,
            cancelled: Cancelled::default(),
        }
    }
}

impl_event!(StepStart, cancellable);

/// 步结束：带上本步的判定。
///
/// 判定是**数据**（[`StepOutcome`]），不是信号 —— 轮是否继续由它推导，不靠钩子顺序。
pub struct StepEnd {
    /// 轮号。
    pub turn: TurnId,
    /// 步号。
    pub step: StepId,
    /// 本步判定。
    pub outcome: StepOutcome,
}

impl StepEnd {
    /// 与事件日志 kind 对齐的名字。
    pub const KIND: &'static str = "step/end";

    /// 第 `turn` 轮的第 `step` 步以 `outcome` 结束。
    pub fn new(turn: TurnId, step: StepId, outcome: StepOutcome) -> Self {
        Self {
            turn,
            step,
            outcome,
        }
    }
}

impl_event!(StepEnd);

/// 轮结束：终止原因、取消来源（如为取消）、失败原因（如为失败）与本轮用量汇总。
pub struct TurnEnd {
    /// 轮号。
    pub turn: TurnId,
    /// 终止原因。
    pub reason: TurnEndReason,
    /// 取消来源：仅当 `reason` 为 [`TurnEndReason::Aborted`] 时有值。
    pub abort_cause: Option<AbortCause>,
    /// 失败原因：仅当 `reason` 为 [`TurnEndReason::Failed`] 时有值。
    pub error: Option<String>,
    /// 本轮用量汇总（provider 没给就是 `None`）。
    pub usage: Option<Usage>,
}

impl TurnEnd {
    /// 与事件日志 kind 对齐的名字。
    pub const KIND: &'static str = "turn/end";

    /// 以 `reason` 结束第 `turn` 轮（无取消来源、无失败原因、无用量）。
    pub fn new(turn: TurnId, reason: TurnEndReason) -> Self {
        Self {
            turn,
            reason,
            abort_cause: None,
            error: None,
            usage: None,
        }
    }

    /// 补上取消来源。
    pub fn with_abort_cause(mut self, cause: AbortCause) -> Self {
        self.abort_cause = Some(cause);
        self
    }

    /// 补上失败原因。
    pub fn with_error(mut self, error: impl Into<String>) -> Self {
        self.error = Some(error.into());
        self
    }

    /// 补上本轮用量汇总。
    pub fn with_usage(mut self, usage: Usage) -> Self {
        self.usage = Some(usage);
        self
    }
}

impl_event!(TurnEnd);
