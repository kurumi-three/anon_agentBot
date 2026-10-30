//! 上下文管理：一串按时间顺序排列的消息，就是模型下一轮看到的全部内容。
//!
//! 这一层只管**顺序与归属**：谁说了什么、按什么顺序进入上下文。
//! 组装成 provider 请求、裁剪窗口、压缩摘要都是后续的事，它们都建立在这条序列之上。
//!
//! 内部用 `Mutex`：对话线程写，界面线程或其它监听器可能同时读。

use std::sync::Mutex;

use crate::context::message::{Message, Role};

/// 对话上下文。
pub struct History {
    messages: Mutex<Vec<Message>>,
}

impl History {
    /// 空上下文。
    pub fn new() -> Self {
        Self::from_messages(Vec::new())
    }

    /// 用一段既有消息开篇（例如系统提示或恢复出来的历史）。
    pub fn from_messages(messages: Vec<Message>) -> Self {
        Self {
            messages: Mutex::new(messages),
        }
    }

    /// 追加一条消息。
    pub fn push(&self, message: Message) {
        self.messages.lock().unwrap().push(message);
    }

    /// 当前全部消息的快照 —— 构造请求时用它，避免把锁带进 provider。
    pub fn snapshot(&self) -> Vec<Message> {
        self.messages.lock().unwrap().clone()
    }

    /// 消息条数。
    pub fn len(&self) -> usize {
        self.messages.lock().unwrap().len()
    }

    /// 是否还没有任何消息。
    pub fn is_empty(&self) -> bool {
        self.messages.lock().unwrap().is_empty()
    }

    /// 最后一条消息。
    pub fn last(&self) -> Option<Message> {
        self.messages.lock().unwrap().last().cloned()
    }

    /// 最后一条某个角色的消息（例如"用户最后说了什么"）。
    pub fn last_of(&self, role: Role) -> Option<Message> {
        self.messages
            .lock()
            .unwrap()
            .iter()
            .rev()
            .find(|message| message.role == role)
            .cloned()
    }

    /// 清空上下文（新的会话从这里开始）。
    pub fn clear(&self) {
        self.messages.lock().unwrap().clear();
    }
}

impl Default for History {
    fn default() -> Self {
        Self::new()
    }
}
