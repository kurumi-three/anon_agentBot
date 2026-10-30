//! 输入队列（inbox）的投递事件。
//!
//! 循环只认数据：[`InboxTarget`] 决定这条输入是下一步生效还是下一轮生效、要不要唤醒循环。

use crate::agent::InboxTarget;
use crate::impl_event;

/// 输入队列收到一条投递。
///
/// 投递本身是数据，不带定位信息（"哪一轮在收"由投递时机的日志承担）。
pub struct InboxPushed {
    /// 投递目标（followup / steer / inject）。
    pub target: InboxTarget,
    /// 正文。
    pub content: String,
}

impl InboxPushed {
    /// 与事件日志 kind 对齐的名字（给人看的，**不参与事件标识**）。
    pub const KIND: &'static str = "inbox/pushed";

    /// 以 `target` 投递一条 `content`。
    pub fn new(target: InboxTarget, content: impl Into<String>) -> Self {
        Self {
            target,
            content: content.into(),
        }
    }
}

impl_event!(InboxPushed);
