//! token 用量。

use serde::Deserialize;

/// 一次调用的 token 用量，全部取自服务端返回的 `usage`。
#[derive(Debug, Default, Clone, Deserialize)]
pub struct Usage {
    #[serde(default)]
    pub prompt_tokens: u32,
    #[serde(default)]
    pub completion_tokens: u32,
    #[serde(default)]
    pub total_tokens: u32,
    /// DeepSeek 口径的缓存命中数。
    #[serde(default)]
    pub prompt_cache_hit_tokens: u32,
    /// DeepSeek 口径的缓存未命中数。
    #[serde(default)]
    pub prompt_cache_miss_tokens: u32,
    /// OpenAI 口径的输入明细。
    #[serde(default)]
    pub prompt_tokens_details: Option<PromptTokensDetails>,
    /// 输出明细，推理 token 数在这里。
    #[serde(default)]
    pub completion_tokens_details: Option<CompletionTokensDetails>,
}

#[derive(Debug, Default, Clone, Deserialize)]
pub struct PromptTokensDetails {
    #[serde(default)]
    pub cached_tokens: u32,
}

#[derive(Debug, Default, Clone, Deserialize)]
pub struct CompletionTokensDetails {
    #[serde(default)]
    pub reasoning_tokens: u32,
}

impl Usage {
    /// 缓存命中数：DeepSeek 与 OpenAI 两种口径都认。
    pub fn cached(&self) -> u32 {
        if self.prompt_cache_hit_tokens > 0 {
            return self.prompt_cache_hit_tokens;
        }

        self.prompt_tokens_details
            .as_ref()
            .map(|detail| detail.cached_tokens)
            .unwrap_or(0)
    }

    /// 缓存未命中数；服务端没给就用「输入 − 命中」推算。
    pub fn missed(&self) -> u32 {
        if self.prompt_cache_miss_tokens > 0 {
            return self.prompt_cache_miss_tokens;
        }

        self.prompt_tokens.saturating_sub(self.cached())
    }

    /// 输出中的推理 token 数。
    pub fn reasoning(&self) -> u32 {
        self.completion_tokens_details
            .as_ref()
            .map(|detail| detail.reasoning_tokens)
            .unwrap_or(0)
    }

    /// 缓存命中率（0.0–1.0）；没有输入 token 时返回 0。
    pub fn cache_hit_ratio(&self) -> f64 {
        if self.prompt_tokens == 0 {
            return 0.0;
        }

        f64::from(self.cached()) / f64::from(self.prompt_tokens)
    }

    /// 是否携带任何用量数据（部分兼容端点不返回 `usage`）。
    pub fn is_empty(&self) -> bool {
        self.total_tokens == 0
    }
}
