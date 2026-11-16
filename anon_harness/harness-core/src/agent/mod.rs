//! 对话循环：一轮里按步调用模型，步内执行工具。
//!
//! ```text
//! 用户输入 → 写上下文 → TurnStart
//!   step N: StepStart → model.complete(快照, 工具清单)
//!     ├─ 无工具调用 → 写助手消息 → StepEnd(结论) → TurnEnd
//!     └─ 有工具调用 → 写助手消息 → 逐个 call:
//!          ToolCallRequested（可取消）→ 执行 → ToolResult → 写 tool 消息
//!        → StepEnd(Continue) → step N+1
//! ```
//!
//! 纪律（见 [`harness_api::agent`]）：**判据都是数据** —— 步结束 = 没有工具调用；
//! 轮结束 = 某步给出结论。循环不靠钩子顺序表达结束。
//!
//! 授权：执行工具前调用调用方给的 `approve` 回调（策略在调用方，循环不预设哪些算危险）。
//! 拒绝不终止轮，原因作为失败结果回到模型，由它改道。
//!
//! 不做的：上下文压缩、按轮裁剪 —— 它们建立在这条骨架上，另起。
//!
//! 策略来源：工具执行需要沙箱策略，当前取宿主的部署默认策略
//! （[`DEFAULT_HUB`]），会话级策略等有需要再从这里传进来。

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::Arc;
use std::sync::RwLock;
use std::sync::atomic::{AtomicU64, Ordering};

use harness_api::agent::{StepOutcome, TurnEndReason, TurnId, Usage};
use harness_api::context::event::{AssistantMessage, ToolResult, UserMessage};
use harness_api::context::{History, Message, ToolCall, user};
use harness_api::event::agent::{StepEnd, StepStart, ToolCallRequested, TurnEnd, TurnStart};
use harness_api::event::{Cancellable, Event, EventService};
use harness_api::model::{Delta, LlmModel};
use harness_api::prompt::PromptService;
use harness_api::tool::{ToolContext, ToolOutcome, ToolService};

use crate::sandbox::fs::DEFAULT_HUB;

/// 一轮最多走多少步：防止模型在工具之间无限循环（步数预算）。
const MAX_STEPS: u64 = 32;

/// 对话的执行者。
///
/// 持有生成模型、事件服务、工具容器与**跨轮存在的上下文** ——
/// 上下文放在这里，而不是每次调用现拼，这是多轮能成立的原因。
pub struct Agent {
    /// 生成模型：可被 TUI 的后端选择器换掉，所以放在读写锁里。
    ///
    /// 每步开始时取一次，换模型对**下一步**生效，不会把一步切成两种后端。
    model: RwLock<&'static dyn LlmModel>,
    events: &'static dyn EventService,
    tools: &'static dyn ToolService,
    history: Arc<History>,
    /// 轮号计数器：从 1 开始，单调递增。
    turns: AtomicU64,
}

impl Agent {
    /// 装配：系统提示（agent 规则 + 包 catalog + 插件段）+ 空对话。
    ///
    /// 提示容器显式传入（与 model / events / tools 一样）：插件接替了
    /// `harness:prompt` 时，这里拿到的就是接替者，不需要再查一次服务表。
    pub fn new(
        model: &'static dyn LlmModel,
        events: &'static dyn EventService,
        tools: &'static dyn ToolService,
        prompts: &'static dyn PromptService,
    ) -> Self {
        let messages = vec![Message::system(crate::prompt::render(prompts))];

        Self::with_history(
            model,
            events,
            tools,
            Arc::new(History::from_messages(messages)),
        )
    }

    /// 装配（带既有上下文：恢复出来的历史、自定系统提示等）。
    pub fn with_history(
        model: &'static dyn LlmModel,
        events: &'static dyn EventService,
        tools: &'static dyn ToolService,
        history: Arc<History>,
    ) -> Self {
        Self {
            model: RwLock::new(model),
            events,
            tools,
            history,
            turns: AtomicU64::new(0),
        }
    }

    /// 换掉生成模型（下一步生效）。
    pub fn set_model(&self, model: &'static dyn LlmModel) {
        *self.model.write().unwrap() = model;
    }

    /// 当前生成模型。
    fn current_model(&self) -> &'static dyn LlmModel {
        *self.model.read().unwrap()
    }

    /// 模型展示名（界面用它告诉用户当前接的是谁）。
    pub fn model_label(&self) -> String {
        self.current_model().label()
    }

    /// 是否真的会调用模型（降级件返回 `false`）。
    pub fn is_live(&self) -> bool {
        self.current_model().is_live()
    }

    /// 跑一轮：写上下文 → 发事件 → 循环步进，直到模型给出结论。
    ///
    /// **会阻塞到本轮结束**，调用方负责把它放到后台线程。
    ///
    /// `approve` 在每次工具执行前调用一次：返回 `false` 表示用户拒绝，
    /// 拒绝理由作为失败结果回到模型（不终止轮）。
    pub fn say(
        &self,
        input: &str,
        on_delta: &mut dyn FnMut(Delta),
        approve: &mut dyn FnMut(&ToolCall) -> bool,
    ) {
        let turn = self.turns.fetch_add(1, Ordering::Relaxed) + 1;

        let mut start = TurnStart::new(turn);
        self.emit(&mut start);

        if start.is_cancelled() {
            let reason = start.cancel_reason().unwrap_or("被拦截").to_string();
            self.emit(&mut TurnEnd::new(turn, TurnEndReason::Blocked).with_error(reason));
            return;
        }

        // 用户消息先落上下文：即便模型调用失败，这句话也确实进过上下文
        let message = user(input);
        self.history.push(message.clone());
        self.emit(&mut UserMessage::new(turn, message));

        self.run_turn(turn, on_delta, approve);
    }

    /// 步进循环：每步一次模型调用，步内的工具调用同步执行。
    fn run_turn(
        &self,
        turn: TurnId,
        on_delta: &mut dyn FnMut(Delta),
        approve: &mut dyn FnMut(&ToolCall) -> bool,
    ) {
        let mut step = 1;
        let mut total_usage = None;

        loop {
            let mut start = StepStart::new(turn, step);
            self.emit(&mut start);

            // 权限 / 门禁在步级拦截：本步不给结论，轮按 Blocked 收尾
            if start.is_cancelled() {
                self.emit(&mut StepEnd::new(turn, step, StepOutcome::Blocked));
                self.emit(&mut TurnEnd::new(turn, TurnEndReason::Blocked));
                return;
            }

            let tools = self.tools.list();
            let model = self.current_model();
            let reply = match model.stream(&self.history.snapshot(), &tools, on_delta) {
                Ok(reply) => reply,
                Err(error) => {
                    self.emit(&mut StepEnd::new(turn, step, StepOutcome::Failed));

                    let mut end =
                        self.end_with(turn, TurnEndReason::Failed, Some(error), total_usage);
                    self.emit(&mut end);
                    return;
                }
            };

            let usage = reply.usage;
            total_usage = merge_usage(total_usage, usage);

            let finish_reason = reply.finish_reason.clone();
            let calls = reply.tool_calls.clone();

            // 助手消息先落上下文：解码失败时上下文不留半条消息，成功则工具结果要接在它后面
            let message = Message::from(reply);
            self.history.push(message.clone());

            let mut assistant = AssistantMessage::new(turn, step, message);

            if let Some(usage) = usage {
                assistant = assistant.with_usage(usage);
            }

            self.emit(&mut assistant);

            if calls.is_empty() {
                let (reason, error) = conclusion_of(&finish_reason);
                self.emit(&mut StepEnd::new(turn, step, step_outcome(reason)));

                let mut end = self.end_with(turn, reason, error, total_usage);
                self.emit(&mut end);
                return;
            }

            for call in &calls {
                let outcome = self.run_tool(turn, step, call, approve);
                let mut result = if outcome.is_error() {
                    ToolResult::failed(turn, step, call, outcome.content())
                } else {
                    ToolResult::ok(turn, step, call, outcome.content())
                };

                self.emit(&mut result);
                self.history
                    .push(Message::tool(call.id.clone(), result.content.clone()));
            }

            self.emit(&mut StepEnd::new(turn, step, StepOutcome::Continue));

            if step >= MAX_STEPS {
                let error = format!("步数预算耗尽（{MAX_STEPS} 步）");
                let mut end = self.end_with(
                    turn,
                    TurnEndReason::BudgetExhausted,
                    Some(error),
                    total_usage,
                );
                self.emit(&mut end);
                return;
            }

            step += 1;
        }
    }

    /// 执行一次工具调用：先过门禁事件，再问调用方是否授权，最后兜住 panic。
    fn run_tool(
        &self,
        turn: TurnId,
        step: u64,
        call: &ToolCall,
        approve: &mut dyn FnMut(&ToolCall) -> bool,
    ) -> ToolOutcome {
        let mut gate = ToolCallRequested::new(turn, step, call.clone());
        self.emit(&mut gate);

        // 被取消不终止轮：拒绝理由作为失败结果回到模型，由它改道
        if gate.is_cancelled() {
            let reason = gate.cancel_reason().unwrap_or("被拦截");

            return ToolOutcome::failed(format!("工具调用被拒绝：{reason}"));
        }

        let Some(tool) = self.tools.get(&call.function.name) else {
            return ToolOutcome::failed(format!("未知工具：{}", call.function.name));
        };

        // 授权由调用方决定（TUI 弹窗 / 无人值守直接放行），循环不猜哪些工具危险
        if !approve(call) {
            return ToolOutcome::failed(format!("用户拒绝执行工具「{}」", call.function.name));
        }

        let context = ToolContext {
            turn,
            step,
            policy: DEFAULT_HUB.default_policy(),
        };

        // 工具实现由插件提供：panic 必须在这里兜住，不能让一次调用把宿主带走
        match catch_unwind(AssertUnwindSafe(|| {
            tool.execute(&call.function.arguments, &context)
        })) {
            Ok(outcome) => outcome,
            Err(_) => ToolOutcome::failed(format!(
                "工具「{}」执行时 panic，已跳过",
                call.function.name
            )),
        }
    }

    /// 构造并发出轮结束事件。
    fn end_with(
        &self,
        turn: TurnId,
        reason: TurnEndReason,
        error: Option<String>,
        usage: Option<Usage>,
    ) -> TurnEnd {
        let mut end = TurnEnd::new(turn, reason);

        if let Some(error) = error {
            end = end.with_error(error);
        }

        if let Some(usage) = usage {
            end = end.with_usage(usage);
        }

        end
    }

    /// 派发一个事件。监听器与取消位都由事件服务处理，这里不解释后果。
    fn emit(&self, event: &mut dyn Event) {
        self.events.emit(event);
    }
}

/// 两步用量相加；任一为空按另一个走（provider 不保证每步都给用量）。
fn merge_usage(total: Option<Usage>, step: Option<Usage>) -> Option<Usage> {
    match (total, step) {
        (None, step) => step,
        (total, None) => total,
        (Some(total), Some(step)) => Some(Usage::new(
            total.prompt_tokens.saturating_add(step.prompt_tokens),
            total
                .completion_tokens
                .saturating_add(step.completion_tokens),
            total.total_tokens.saturating_add(step.total_tokens),
        )),
    }
}

/// 轮的终止原因 → 本步判定：步结束与轮结束共用同一次推导，避免两处漂移。
fn step_outcome(reason: TurnEndReason) -> StepOutcome {
    match reason {
        TurnEndReason::Completed => StepOutcome::Completed,
        TurnEndReason::MaxTokens => StepOutcome::MaxTokens,
        TurnEndReason::Blocked => StepOutcome::Blocked,
        TurnEndReason::Aborted => StepOutcome::Aborted,
        TurnEndReason::Failed | TurnEndReason::Interrupted => StepOutcome::Failed,
        TurnEndReason::BudgetExhausted => StepOutcome::BudgetExhausted,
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
        Some("tool_calls") => {
            failed("结束原因是 tool_calls，但响应里没有任何工具调用（后端异常）".to_string())
        }
        Some(other) => failed(format!("模型给出了未知的结束原因（finish_reason={other}）")),
    }
}
