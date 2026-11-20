//! 提问事件：需要用户给一个答案的工具（或服务）发出它，**同步**等监听器填回。
//!
//! 与门禁事件的区别是**可被应答**：监听器在 `on_event` 里把答案写回事件，
//! 派发方在 `emit` 返回后读取。没有监听器 = 没人应答 = 派发方按「无法交互」处理，
//! 降级因此不需要额外的默认实现 —— 界面想提供交互就自己挂监听器，不挂就没有。
//!
//! 应答纪律：
//!
//! - 只在**本次 `emit` 调用内**有效：监听器不得保存事件引用（生命周期也不允许）；
//! - **先填者生效**：多个监听器时，后来的看到已有答案就不再抢答；
//! - 监听器可以在 `on_event` 里阻塞等用户：事件总线派发时不持表锁
//!   （见 `DefaultEventService::emit`），阻塞不会连累其他线程的事件派发；
//! - 界面把「用户跳过 / 界面被关闭」表达为**空答案**（[`Answer::default`]），
//!   不用取消位 —— 取消位留给「主动拒绝并说明原因」；
//! - 字段只有**同一编译产物内**的监听器能读（`as_any_mut` 的 `TypeId` 跨 dylib 不唯一）：
//!   界面监听器要跟着宿主一起编，任务落点与 TUI 监听器一致；插件只能看到 trait object
//!   一侧（例如用取消位拒绝），读不到问题正文。

use crate::agent::{StepId, TurnId};
use crate::event::Cancelled;
use crate::impl_event;

/// 一个候选答案。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct QuestionOption {
    /// 候选文本：模型看到的就是它，界面显示的就是它。
    pub label: String,
    /// 可选的补充说明，界面上以灰色显示在候选后面。
    pub description: Option<String>,
}

/// 用户给出的答案。
///
/// 候选与自由输入**可以同时回来**（界面允许多选 + 补充说明），所以不是二选一的枚举。
/// 空答案表示用户跳过了这个问题。
#[derive(Debug, Default, Clone, PartialEq, Eq)]
pub struct Answer {
    /// 选中的候选（多选时多个）。
    pub chosen: Vec<String>,
    /// 自由输入的回答（没有就是 `None`）。
    pub text: Option<String>,
}

impl Answer {
    /// 是否什么都没答（用户跳过 / 界面被关闭）。
    pub fn is_empty(&self) -> bool {
        self.chosen.is_empty() && self.text.as_deref().is_none_or(str::is_empty)
    }
}

/// 应答位：只认第一次写入。
#[derive(Debug, Default, Clone, PartialEq, Eq)]
struct AnswerSlot(Option<Answer>);

/// 请求用户回答一个问题。
///
/// **可取消**：界面可以置位拒绝（带原因），派发方据此收尾；取消与「空答案」的差别是
/// 前者能带回原因，后者表示「用户只是跳过了」。
pub struct QuestionRequested {
    /// 轮号。
    pub turn: TurnId,
    /// 步号。
    pub step: StepId,
    /// 发问方：工具名或服务名，界面用来说明「谁在问」。
    pub source: &'static str,
    /// 短标题（给弹窗标题栏）；`None` 表示界面自己定。
    pub header: Option<String>,
    /// 问题正文。
    pub text: String,
    /// 候选答案；空表示自由输入。
    pub options: Vec<QuestionOption>,
    /// 是否允许一次选中多个候选。
    pub multi: bool,
    /// 监听器填回来的答案（先填者生效）。
    answer: AnswerSlot,
    cancelled: Cancelled,
}

impl QuestionRequested {
    /// 与事件日志 kind 对齐的名字（给人看的，**不参与事件标识**）。
    pub const KIND: &'static str = "question/requested";

    /// 第 `turn` 轮第 `step` 步，`source` 向用户提问 `text`。
    pub fn new(
        turn: TurnId,
        step: StepId,
        source: &'static str,
        header: Option<String>,
        text: String,
        options: Vec<QuestionOption>,
        multi: bool,
    ) -> Self {
        Self {
            turn,
            step,
            source,
            header,
            text,
            options,
            multi,
            answer: AnswerSlot::default(),
            cancelled: Cancelled::default(),
        }
    }

    /// 是否已经被某个监听器答过。
    pub fn is_answered(&self) -> bool {
        self.answer.0.is_some()
    }

    /// 已有的答案。
    pub fn answer(&self) -> Option<&Answer> {
        self.answer.0.as_ref()
    }

    /// 填答案；已有答案时**不覆盖**（先到者生效），返回是否写入。
    pub fn fill(&mut self, answer: Answer) -> bool {
        if self.answer.0.is_some() {
            return false;
        }

        self.answer.0 = Some(answer);

        true
    }
}

impl_event!(QuestionRequested, cancellable);
