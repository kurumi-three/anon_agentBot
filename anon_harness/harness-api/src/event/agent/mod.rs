//! agent 对话的分发事件。
//!
//! 这批事件**不是**会话日志。日志是 append-only 的事实源（先落盘、再 fan-out，用于崩溃重放、
//! fork 与 UI 重建）；这里是**一次性分发 + 可取消拦截** —— 不落盘、不重放、不带历史
//! （见 [`crate::event`] 的边界说明）。
//!
//! 两者刻意对齐同样的 kind 名与定位字段，但用途不同：**日志用来恢复，事件用来观察与拦截**。
//!
//! # 事件集
//!
//! | 事件 | kind | 时机 | 可取消 |
//! | --- | --- | --- | --- |
//! | [`TurnStart`] | `turn/start` | 轮开始（输入已认领，模型未调用） | 是 |
//! | [`StepStart`] | `step/start` | 步开始（消息已组装，模型即将调用） | 是 |
//! | [`ToolCallRequested`] | `tool/call` | 模型请求执行工具，**执行前** | 是 |
//! | [`StepEnd`] | `step/end` | 步结束（带判定） | 否 |
//! | [`TurnEnd`] | `turn/end` | 轮结束（带终止原因与用量） | 否 |
//! | [`InboxPushed`] | `inbox/pushed` | 输入队列收到投递 | 否 |
//!
//! 消息本身的事件（`user/message`、`assistant/message`、`tool/result`）不在本模块 ——
//! 它们描述"上下文里多了什么"，归上下文领域：见 [`crate::context::event`]。
//!
//! 只有**门禁类**事件可取消（轮开始、步开始、工具调用前）：取消只是把状态标在事件上，
//! "取消之后怎么办"由**触发方**负责 —— 轮开始被取消按 `Blocked` 收尾，
//! 工具调用被取消则作为带反馈的结果回到模型，**不终止轮**。
//!
//! # 定位字段
//!
//! 每个事件都带 `turn`（步级事件还带 `step`）。这条纪律在 P1 就要定死：
//! 载荷里没有定位，将来就无法按轮裁剪、重放与折叠 UI。
//!
//! # 监听
//!
//! ```ignore
//! let events = unsafe { service::get::<dyn EventService>() }.expect("事件服务已注册");
//! events.register(EventId::of::<TurnStart>(), Priority::Normal, &TURN_LISTENER);
//! ```
//!
//! 标识由类型全路径派生（[`EventId::of`](crate::event::EventId::of)），宿主与插件求得同一个
//! 字符串 —— 跨 dylib 的监听器拿不到具体字段，能用的只有标识与取消位，所以
//! [`KIND`](TurnStart::KIND) 只是给人看的名字，**不参与标识**。

pub mod gate;
pub mod inbox;
pub mod turn;

pub use gate::ToolCallRequested;
pub use inbox::InboxPushed;
pub use turn::{StepEnd, StepStart, TurnEnd, TurnStart};
