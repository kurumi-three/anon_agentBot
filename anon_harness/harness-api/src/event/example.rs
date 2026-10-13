//! 示例事件：宿主发出、监听器接收，用来端到端跑通事件链路。
//!
//! 事件类型定义在契约层（本 crate），宿主与插件因此看到的是**同一个类型**：
//! 双方都用 `EventId::of::<ExampleEvent>()` 求标识，得到的字符串一致。

use crate::event::Cancelled;
use crate::impl_event;

/// 示例事件。
///
/// `message` 只有**进程内**的监听器读得到：跨 dylib 的监听器拿到的是
/// `&mut dyn Event`，想读字段得靠 `as_any_mut` 做 downcast，
/// 而 `TypeId` 跨编译产物不可靠 —— 插件能用的只有标识与取消位。
pub struct ExampleEvent {
    /// 事件携带的文本。
    pub message: String,
    cancelled: Cancelled,
}

impl ExampleEvent {
    /// 带文本构造。
    pub fn new(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
            cancelled: Cancelled::default(),
        }
    }
}

impl_event!(ExampleEvent, cancellable);
