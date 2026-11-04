//! 最简单轮对话：一句输入进、一段回复出，上下文由 [`History`] 保管。
//!
//! ```text
//! 用户输入 → 写入上下文 → TurnStart / UserMessage 事件
//!          → model.complete(上下文快照) → 回复写入上下文
//!          → AssistantMessage / TurnEnd 事件
//! ```
//!
//! 多轮成立的关键：每次请求送出的是 [`History`] 的完整快照。
//! 持有的是能力引用（[`LlmModel`]），用哪一个由模型目录决定。
//! 刻意不做 turn / step 骨架、工具、预算、流式与上下文压缩（留给后来的循环）。

use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};

use harness_api::agent::{TurnEndReason, TurnId};
use harness_api::context::event::{AssistantMessage, UserMessage};
use harness_api::context::{History, Message, user};
use harness_api::event::agent::{TurnEnd, TurnStart};
use harness_api::event::{Event, EventService};
use harness_api::model::{LlmModel, Reply};

/// 对话的执行者。
///
/// 持有生成模型、事件服务与**跨轮存在的上下文** ——
/// 上下文放在这里，而不是每次调用现拼，这是多轮能成立的原因。
pub struct Agent {
    model: &'static dyn LlmModel,
    events: &'static dyn EventService,
    history: Arc<History>,
    /// 轮号计数器：从 1 开始，单调递增。
    turns: AtomicU64,
}

impl Agent {
    /// 装配（上下文从空开始）。
    pub fn new(model: &'static dyn LlmModel, events: &'static dyn EventService) -> Self {
        Self::with_history(model, events, Arc::new(History::new()))
    }

    /// 装配（带既有上下文：系统提示、恢复出来的历史等）。
    pub fn with_history(
        model: &'static dyn LlmModel,
        events: &'static dyn EventService,
        history: Arc<History>,
    ) -> Self {
        Self {
            model,
            events,
            history,
            turns: AtomicU64::new(0),
        }
    }

    /// 模型展示名（界面用它告诉用户当前接的是谁）。
    pub fn model_label(&self) -> String {
        self.model.label()
    }

    /// 是否真的会调用模型（降级件返回 `false`）。
    pub fn is_live(&self) -> bool {
        self.model.is_live()
    }

    /// 跑一轮：写上下文 → 发事件 → 调模型 → 回复写上下文 → 发事件。
    ///
    /// **会阻塞到模型回复**，调用方负责把它放到后台线程。
    pub fn say(&self, input: &str) {
        let turn = self.turns.fetch_add(1, Ordering::Relaxed) + 1;

        self.emit(&mut TurnStart::new(turn));

        // 用户消息先落上下文：即便模型调用失败，这句话也确实进过上下文
        let message = user(input);
        self.history.push(message.clone());
        self.emit(&mut UserMessage::new(turn, message));

        match self.model.complete(&self.history.snapshot()) {
            Ok(reply) => self.finish_completed(turn, reply),
            Err(error) => self.finish_failed(turn, error),
        }
    }

    /// 成功路径：回复写入上下文 + 助手消息事件 + 轮结束。
    ///
    /// 升格（[`Reply`] → [`Message`]）由模型契约层独占，这里只负责把手上的
    /// 调用元数据（用量、结束原因）分发给两个事件。
    fn finish_completed(&self, turn: TurnId, reply: Reply) {
        let usage = reply.usage;
        let (reason, error) = conclusion_of(&reply.finish_reason);

        let message = Message::from(reply);
        self.history.push(message.clone());

        // 单步场景没有 step 抽象，step 号固定为 1
        let mut assistant = AssistantMessage::new(turn, 1, message);

        if let Some(usage) = usage {
            assistant = assistant.with_usage(usage);
        }

        self.emit(&mut assistant);

        let mut end = TurnEnd::new(turn, reason);

        if let Some(error) = error {
            end = end.with_error(error);
        }

        if let Some(usage) = usage {
            end = end.with_usage(usage);
        }

        self.emit(&mut end);
    }

    /// 失败路径：只有轮结束事件，原因是可读文本。
    fn finish_failed(&self, turn: TurnId, error: String) {
        self.emit(&mut TurnEnd::new(turn, TurnEndReason::Failed).with_error(error));
    }

    /// 派发一个事件。监听器与取消位都由事件服务处理，这里不解释后果。
    fn emit(&self, event: &mut dyn Event) {
        self.events.emit(event);
    }
}

/// 模型的 `finish_reason` → 本轮的终止原因与可读原因。
///
/// 两者一起决定（分开写会漂移：判了 `Failed` 却说不出原因）。后端的结束原因是它自己的
/// 字符串，未知取值是常态，所以兜底分支一律给 `Failed` 并带上原文。
fn conclusion_of(finish_reason: &Option<String>) -> (TurnEndReason, Option<String>) {
    let failed = |reason: String| (TurnEndReason::Failed, Some(reason));

    match finish_reason.as_deref() {
        Some("length") => (TurnEndReason::MaxTokens, None),
        Some("stop") | None => (TurnEndReason::Completed, None),
        Some("content_filter") => failed("内容被安全过滤（content_filter）".to_string()),
        Some("insufficient_system_resource") => {
            failed("推理资源不足（insufficient_system_resource）".to_string())
        }
        Some("aborted") => failed("生成被中断（aborted）".to_string()),
        Some("tool_calls") => failed("模型请求了工具调用（当前未实现工具）".to_string()),
        Some(other) => failed(format!("模型给出了未知的结束原因（finish_reason={other}）")),
    }
}
