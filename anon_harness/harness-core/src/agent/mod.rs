//! 最简单轮对话：一句输入进、一段回复出，上下文由 [`History`] 保管。
//!
//! 刻意**不做**的事（留给后来的循环）：turn / step 骨架、多步、工具、预算、
//! 终止路径全集、流式、上下文裁剪与压缩。
//!
//! 一轮的完整动作：
//!
//! ```text
//! 用户输入 → 写入上下文 → TurnStart / UserMessage 事件
//!          → model.complete(上下文快照) → 回复写入上下文
//!          → AssistantMessage / TurnEnd 事件
//! ```
//!
//! **多轮成立的关键**：每次请求送出的是 [`History`] 的完整快照，
//! 所以模型看得到之前每一轮的用户输入与助手回复。
//!
//! 持有的是**能力引用**（[`LlmModel`]）而不是某个具体后端：用哪一个由模型目录决定，
//! 换后端（DeepSeek → 本地模型 → 插件提供的后端）不需要改这里。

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

/// 模型的 `finish_reason` → **本轮的终止原因与可读原因**。
///
/// 两件事刻意一起决定，不写成两个 match：分开写就会漂移 ——
/// 要么 `reason_of` 判了 `Failed` 而 `failure_of` 说不出原因（界面只显示"失败"），
/// 要么反过来把 `stop` 当成失败。判据是**数据**（后端给的枚举值），不做信号推断。
///
/// 后端的结束原因是它自己的字符串，未知取值是常态而非异常 ——
/// 所以兜底分支一定给 `Failed` + 把原文带上。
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

#[cfg(test)]
mod tests {
    use std::sync::LazyLock;
    use std::sync::Mutex;

    use harness_api::Priority;
    use harness_api::context::Role;
    use harness_api::event::{EventId, EventListener};

    use super::*;
    use crate::event::DefaultEventService;
    use crate::model::offline::UnavailableLlm;

    /// 每个测试自己的事件服务，避免动宿主那份全局表。
    static EVENTS: LazyLock<DefaultEventService> = LazyLock::new(DefaultEventService::new);

    /// 降级生成件（不是 unit struct 的字面量提升，放静态里更直白）。
    static OFFLINE_LLM: UnavailableLlm = UnavailableLlm;

    /// 记下每一次轮结束：失败原因到底有没有被说出来。
    static ENDS: Mutex<Vec<(TurnEndReason, Option<String>)>> = Mutex::new(Vec::new());

    struct EndListener;

    impl EventListener for EndListener {
        fn on_event(&self, event: &mut dyn Event) {
            if let Some(end) = event.as_any_mut().downcast_ref::<TurnEnd>() {
                ENDS.lock().unwrap().push((end.reason, end.error.clone()));
            }
        }
    }

    static END_LISTENER: EndListener = EndListener;

    /// 没有真后端时：**失败被说出来**，且上下文里**不会多出助手消息**。
    ///
    /// 这条是"降级件只说不、不编造"的守卫 —— 编出来的助手消息会被写进上下文，
    /// 变成后续轮次里的假事实，而且不报错。
    #[test]
    fn a_missing_backend_fails_the_turn_without_inventing_a_reply() {
        let events: &'static DefaultEventService = &EVENTS;
        let end_id = EventId::of::<TurnEnd>();

        assert!(events.register(end_id, Priority::Normal, &END_LISTENER));
        ENDS.lock().unwrap().clear();

        let history = Arc::new(History::new());
        let agent = Agent::with_history(&OFFLINE_LLM, events, Arc::clone(&history));

        agent.say("你好");

        let ends = ENDS.lock().unwrap();
        assert_eq!(ends.len(), 1, "一轮应当只结束一次");
        assert_eq!(ends[0].0, TurnEndReason::Failed, "缺后端应当是失败");
        assert!(
            ends[0]
                .1
                .as_deref()
                .is_some_and(|error| error.contains("models.llm")),
            "失败原因要指出去哪儿配置：{:?}",
            ends[0]
        );
        drop(ends);

        // 上下文里只有用户那句话
        let messages = history.snapshot();
        assert_eq!(messages.len(), 1, "不该凭空多出助手消息");
        assert_eq!(messages[0].role, Role::User);

        events.unregister(end_id, &END_LISTENER);
    }

    #[test]
    fn a_completed_turn_needs_no_error_text() {
        for reason in [None, Some("stop".to_string())] {
            assert_eq!(
                conclusion_of(&reason),
                (TurnEndReason::Completed, None),
                "{reason:?} 是正常结束"
            );
        }

        assert_eq!(
            conclusion_of(&Some("length".to_string())),
            (TurnEndReason::MaxTokens, None),
            "命中上限不是错误"
        );
    }

    /// 判成 `Failed` 的每一种取值都必须给得出原因 ——
    /// 否则界面只会显示"失败"，用户拿不到任何线索。
    #[test]
    fn every_failed_turn_carries_a_readable_reason() {
        let cases = [
            "content_filter",
            "insufficient_system_resource",
            "aborted",
            "tool_calls",
            "某个后端自己发明的取值",
        ];

        for case in cases {
            let (reason, error) = conclusion_of(&Some(case.to_string()));

            assert_eq!(reason, TurnEndReason::Failed, "{case}");
            let error = error.unwrap_or_else(|| panic!("{case} 缺原因"));
            assert!(!error.trim().is_empty(), "{case} 的原因不该是空白");
        }

        // 未知取值要把原文带出来，否则等于没说
        assert!(
            conclusion_of(&Some("某个后端自己发明的取值".to_string()))
                .1
                .is_some_and(|error| error.contains("某个后端自己发明的取值")),
            "未知取值应当把原文带进原因"
        );
    }
}
