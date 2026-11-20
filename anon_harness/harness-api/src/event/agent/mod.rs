//! agent 对话的分发事件：一次性 fan-out + 可取消拦截，不落盘、不重放。
//!
//! 事件集：`TurnStart` / `StepStart` / `ToolCallRequested`（三者可取消，取消只标状态，
//! 后果由触发方负责）；`QuestionRequested` 是应答型 —— 监听器把答案回填到事件上；
//! 其余是 `StepEnd` / `TurnEnd` / `InboxPushed`。
//! 消息事件（user / assistant / tool）归上下文领域，见 [`crate::context::event`]。
//!
//! 每个事件都带 `turn`（步级还带 `step`）：载荷里没有定位就无法按轮裁剪与折叠。
//! 标识由类型路径派生（[`EventId::of`](crate::event::EventId::of)），`KIND` 只给人看。

pub mod gate;
pub mod inbox;
pub mod question;
pub mod turn;

pub use gate::ToolCallRequested;
pub use inbox::InboxPushed;
pub use question::{Answer, QuestionOption, QuestionRequested};
pub use turn::{StepEnd, StepStart, TurnEnd, TurnStart};
