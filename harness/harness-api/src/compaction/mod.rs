//! 上下文窗口与预算。
//!
//! token 数只有一个权威来源：**服务端返回的 [`Usage`]**。这里不做本地估算，
//! 也不引入 tokenizer —— 只负责把「上一次真实用量」和「窗口上限」放在一起判断压力，
//! 供上层决定要不要压缩历史。
//!
//! 压缩本身（裁剪、修剪、摘要）不在首版范围内；真要做时在这里加策略扩展点，
//! 实现放 `harness-core`。

use crate::stream::Usage;

/// 触发压缩的默认水位：用到窗口的八成。
const DEFAULT_TRIGGER_RATIO: f32 = 0.8;

/// 默认为输出预留的 token。
const DEFAULT_RESERVED_OUTPUT: u32 = 8_192;

/// 上下文预算。
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct TokenBudget {
    /// 模型的上下文窗口。
    pub context_window: u32,
    /// 为输出预留的 token，输入可用量要扣掉它。
    pub reserved_output: u32,
    /// 触发压缩的水位占比（0.0–1.0）。
    pub trigger_ratio: f32,
}

impl TokenBudget {
    /// 按窗口大小建预算，预留与水位取默认值。
    pub fn new(context_window: u32) -> Self {
        Self {
            context_window,
            reserved_output: DEFAULT_RESERVED_OUTPUT,
            trigger_ratio: DEFAULT_TRIGGER_RATIO,
        }
    }

    /// 从模型的声明能力取窗口；未声明时退回给定默认值。
    pub fn from_model(context_window: Option<u32>, fallback: u32) -> Self {
        Self::new(context_window.unwrap_or(fallback))
    }

    pub fn with_reserved_output(mut self, tokens: u32) -> Self {
        self.reserved_output = tokens;
        self
    }

    /// 设置触发水位；非法值（不在 0.0–1.0）会被夹到边界内。
    pub fn with_trigger_ratio(mut self, ratio: f32) -> Self {
        self.trigger_ratio = ratio.clamp(0.0, 1.0);
        self
    }

    /// 输入可用的 token 上限。
    pub fn input_limit(&self) -> u32 {
        self.context_window.saturating_sub(self.reserved_output)
    }

    /// 触发压缩的水位。
    pub fn trigger_threshold(&self) -> u32 {
        let limit = self.input_limit();
        (limit as f32 * self.trigger_ratio) as u32
    }

    /// 上一次输入是否已经到达需要压缩的水位。
    pub fn needs_compaction(&self, last_prompt_tokens: u32) -> bool {
        last_prompt_tokens >= self.trigger_threshold()
    }

    /// 上一次输入是否已经超过窗口（再来一轮必被拒）。
    pub fn is_overflow(&self, last_prompt_tokens: u32) -> bool {
        last_prompt_tokens >= self.input_limit()
    }

    /// 还剩多少输入预算。
    pub fn remaining(&self, last_prompt_tokens: u32) -> u32 {
        self.input_limit().saturating_sub(last_prompt_tokens)
    }
}

/// 会话窗口的运行状态。
///
/// 每收到一次响应就 [`observe`](Self::observe) 一次真实用量，窗口压力判断与用量统计
/// 都基于这些**服务端数据**，不依赖本地估算。
#[derive(Debug, Clone, PartialEq)]
pub struct WindowState {
    budget: TokenBudget,
    /// 最近一次请求的真实输入用量。
    last_prompt_tokens: u32,
    /// 本轮会话累计用量。
    total: Usage,
    /// 已经观察到的轮数。
    turns: u32,
}

impl WindowState {
    pub fn new(budget: TokenBudget) -> Self {
        Self {
            budget,
            last_prompt_tokens: 0,
            total: Usage::default(),
            turns: 0,
        }
    }

    pub fn budget(&self) -> TokenBudget {
        self.budget
    }

    /// 更新预算（切换模型时用）。
    pub fn set_budget(&mut self, budget: TokenBudget) {
        self.budget = budget;
    }

    /// 记录一次响应的用量。
    pub fn observe(&mut self, usage: Usage) {
        if usage.is_empty() {
            return;
        }

        self.last_prompt_tokens = usage.prompt_tokens;
        self.total = self.total.merge(usage);
        self.turns += 1;
    }

    /// 最近一次请求的输入 token 数。
    pub fn last_prompt_tokens(&self) -> u32 {
        self.last_prompt_tokens
    }

    /// 累计用量。
    pub fn total(&self) -> Usage {
        self.total
    }

    pub fn turns(&self) -> u32 {
        self.turns
    }

    /// 本轮的缓存命中率。
    pub fn cache_hit_ratio(&self) -> f64 {
        self.total.cache_hit_ratio()
    }

    /// 是否该压缩历史了。
    pub fn needs_compaction(&self) -> bool {
        self.budget.needs_compaction(self.last_prompt_tokens)
    }

    /// 是否已经超出窗口。
    pub fn is_overflow(&self) -> bool {
        self.budget.is_overflow(self.last_prompt_tokens)
    }

    /// 剩余输入预算。
    pub fn remaining(&self) -> u32 {
        self.budget.remaining(self.last_prompt_tokens)
    }

    /// 窗口占用比例（0.0–1.0）。
    pub fn pressure(&self) -> f32 {
        let limit = self.budget.input_limit();
        if limit == 0 {
            return 0.0;
        }

        (self.last_prompt_tokens as f32 / limit as f32).min(1.0)
    }
}
