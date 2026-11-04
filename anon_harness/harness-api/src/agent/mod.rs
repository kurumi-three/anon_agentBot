//! agent 对话的数据契约：轮 / 步的定位、结束判定、取消来源、输入队列目标、用量。
//!
//! 层次：`turn`（用户一次输入引发的全部活动，对外是持久化 / 幂等 / 计费单位）
//! 包含若干 `step`（一次模型调用 + 它请求的全部工具执行）。
//!
//! 纪律是**判据都是数据，不是信号**：这一步结束 = 模型消息里没有 tool call；
//! 这一轮结束 = 本步给出结论且输入队列为空。不靠钩子顺序表达结束，所以全部可序列化。

/// 轮号：从 1 开始，单调递增。轮对外可见，必须能跨进程恢复。
pub type TurnId = u64;

/// 步号：轮内从 1 开始。步是 harness 内部概念，只出现在事件流与状态栏里。
pub type StepId = u64;

/// 一次模型调用的用量，字段与 wire 格式一一对应（价格由上层算）。
#[derive(Debug, Default, Clone, Copy, PartialEq, Eq)]
pub struct Usage {
    /// 输入 token。
    pub prompt_tokens: u32,
    /// 输出 token。
    pub completion_tokens: u32,
    /// 合计 token（provider 给出，不由前两项相加，避免覆盖缓存折扣口径）。
    pub total_tokens: u32,
}

impl Usage {
    /// 直接给出三项。
    pub const fn new(prompt_tokens: u32, completion_tokens: u32, total_tokens: u32) -> Self {
        Self {
            prompt_tokens,
            completion_tokens,
            total_tokens,
        }
    }
}

/// 单步的结束判定。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StepOutcome {
    /// 模型不再调用工具（或工具结果要求收尾），本步给出结论。
    Completed,
    /// 有工具调用且结果未要求收尾：轮内继续下一步。
    Continue,
    /// 命中输出上限。**粘性**：后续正常结束的步不得把它降级。
    MaxTokens,
    /// 组装消息阶段被否决（权限、门禁）。
    Blocked,
    /// 被取消（用户 / 父级 / 钩子 / 释放）。
    Aborted,
    /// 抛出错误。插件失败只关轮，不关循环。
    Failed,
    /// 步数 / token / 墙钟预算耗尽。
    BudgetExhausted,
}

impl StepOutcome {
    /// 人类可读名，用于状态栏与日志。
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Completed => "completed",
            Self::Continue => "continue",
            Self::MaxTokens => "max_tokens",
            Self::Blocked => "blocked",
            Self::Aborted => "aborted",
            Self::Failed => "failed",
            Self::BudgetExhausted => "budget_exhausted",
        }
    }

    /// 是否给出了结论（决定轮是否可能结束）。
    pub const fn concludes(self) -> bool {
        !matches!(self, Self::Continue)
    }
}

/// 一轮的终止原因。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TurnEndReason {
    /// 模型不再调用工具，或工具结果要求收尾。
    Completed,
    /// 任一步命中输出上限（粘性）。
    MaxTokens,
    /// 组装消息阶段被否决（权限、门禁）。
    Blocked,
    /// 被取消。
    Aborted,
    /// 任何抛出。
    Failed,
    /// 崩溃修复：为未闭合的末轮补写结束事件，**从不实时发出**。
    Interrupted,
    /// 预算耗尽（耗尽后不带工具再问一次，让模型产出最终答复）。
    BudgetExhausted,
}

impl TurnEndReason {
    /// 人类可读名。
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Completed => "completed",
            Self::MaxTokens => "max_tokens",
            Self::Blocked => "blocked",
            Self::Aborted => "aborted",
            Self::Failed => "failed",
            Self::Interrupted => "interrupted",
            Self::BudgetExhausted => "budget_exhausted",
        }
    }
}

/// 取消的来源；取消之后怎么办由触发方负责，这里只记录是谁取消的。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AbortCause {
    /// 用户（TUI 里按取消键、主模块下指令）。
    User,
    /// 父级：调用方放弃了这个轮。
    Parent,
    /// 钩子：监听器在事件上置位。
    Hook,
    /// 释放：资源被回收。
    Release,
}

impl AbortCause {
    /// 人类可读名。
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::User => "user",
            Self::Parent => "parent",
            Self::Hook => "hook",
            Self::Release => "release",
        }
    }
}

/// 输入队列（inbox）的投递目标：差别只在生效时机与是否唤醒循环。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum InboxTarget {
    /// 下一轮生效（TUI 空闲时回车）。
    Followup,
    /// 下一步生效（用户中途插话、钩子想续一步）。
    Steer,
    /// 下一步生效但不唤醒循环（钩子补充上下文）。
    Inject,
}

impl InboxTarget {
    /// 人类可读名。
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Followup => "followup",
            Self::Steer => "steer",
            Self::Inject => "inject",
        }
    }

    /// 投递后是否会唤醒循环。
    pub const fn wakes_loop(self) -> bool {
        !matches!(self, Self::Inject)
    }
}
