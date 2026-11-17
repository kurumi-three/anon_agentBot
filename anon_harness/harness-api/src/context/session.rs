//! 会话：一段对话的容器。
//!
//! 现在只管两件事：**身份**（[`SessionId`]）与**消息序列**（[`History`]）。
//! 窗口预算、裁剪、压缩、遗忘与持久化都建立在这上面，另起。
//!
//! 一段对话一个 `Session`：主对话一个，将来派出去的任务各一个。
//! 执行器（`Agent`）只引用它，不拥有状态，
//! 所以同一份上下文可以被多个代理、多个界面看到。

use std::sync::atomic::{AtomicU64, Ordering};

use crate::context::history::History;
use crate::context::message::Message;

/// 会话身份：进程内单调递增。
///
/// 只在进程内唯一 —— 跨进程的稳定身份等会话落盘时再定。
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct SessionId(u64);

impl SessionId {
    /// 取一个新的身份。
    pub fn next() -> Self {
        static NEXT: AtomicU64 = AtomicU64::new(1);
        Self(NEXT.fetch_add(1, Ordering::Relaxed))
    }
}

impl std::fmt::Display for SessionId {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "session-{}", self.0)
    }
}

/// 会话容器：身份 + 消息序列。
pub struct Session {
    id: SessionId,
    history: History,
}

impl Session {
    /// 空上下文。
    pub fn new() -> Self {
        Self::from_messages(Vec::new())
    }

    /// 用一段既有消息开篇（例如系统提示或恢复出来的历史）。
    pub fn from_messages(messages: Vec<Message>) -> Self {
        Self {
            id: SessionId::next(),
            history: History::from_messages(messages),
        }
    }

    /// 会话身份。
    pub fn id(&self) -> SessionId {
        self.id
    }

    /// 消息序列。
    pub fn history(&self) -> &History {
        &self.history
    }
}

impl Default for Session {
    fn default() -> Self {
        Self::new()
    }
}
