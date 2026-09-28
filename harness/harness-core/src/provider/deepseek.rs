//! DeepSeek 适配器。
//!
//! DeepSeek 说的是 OpenAI 兼容协议，因此实现直接复用 [`super::openai`]，
//! 这一层只固定官方端点、现役模型与 thinking 参数风格。
//!
//! 用法：
//!
//! ```text
//! let provider = providers::deepseek::provider("sk-xxx")?;
//! ```

use super::openai::{OpenAiConfig, OpenAiProvider, ReasoningStyle};
use harness_api::error::ProviderError;
use harness_api::provider::ModelSpec;

/// DeepSeek 官方端点。
pub const BASE_URL: &str = "https://api.deepseek.com";

/// 现役模型：`deepseek-flash`。
pub const FLASH: &str = "deepseek-flash";

/// 现役模型：`deepseek-v4-pro`。
pub const V4_PRO: &str = "deepseek-v4-pro";

/// 两个现役模型的上下文窗口。
const CONTEXT_WINDOW: u32 = 1_048_576;

/// 两个现役模型的最大输出。
const MAX_OUTPUT: u32 = 393_216;

/// 提供方 id，同时是注册表的键。
pub const ID: &str = "deepseek";

/// 现役模型清单。
///
/// `deepseek-chat` 与 `deepseek-reasoner` 已于 2026-07-24 停止提供，请求旧名字虽然仍返回 200，
/// 但会被服务端静默改写成 `deepseek-flash`，因此这里只声明现役模型。
pub fn models() -> Vec<ModelSpec> {
    vec![
        ModelSpec::new(FLASH, CONTEXT_WINDOW)
            .with_max_output_tokens(MAX_OUTPUT)
            .with_tools()
            .with_reasoning(),
        ModelSpec::new(V4_PRO, CONTEXT_WINDOW)
            .with_max_output_tokens(MAX_OUTPUT)
            .with_tools()
            .with_reasoning(),
    ]
}

/// DeepSeek 默认配置。
///
/// 两处与通用 OpenAI 兼容端点不同，都由这里固定：
/// thinking 参数走 DeepSeek 的 `thinking.type` + `reasoning_effort`；
/// 带工具时**必须**回传 `reasoning_content`（否则服务端 400）。
pub fn config(api_key: impl Into<String>) -> OpenAiConfig {
    OpenAiConfig::new(BASE_URL)
        .with_id(ID)
        .with_api_key(api_key)
        .with_models(models())
        .with_reasoning_style(ReasoningStyle::DeepSeek)
        .with_reasoning_content_round_trip(true)
}

/// 构造 DeepSeek 提供方。
pub fn provider(api_key: impl Into<String>) -> Result<OpenAiProvider, ProviderError> {
    OpenAiProvider::new(config(api_key))
}

#[cfg(test)]
mod tests {
    use super::*;
    use harness_api::ChatProvider;

    #[test]
    fn declares_only_live_models() {
        let specs = models();
        let ids: Vec<&str> = specs.iter().map(|spec| spec.id.as_str()).collect();

        assert_eq!(ids, vec![FLASH, V4_PRO]);
        // 旧名字已停止提供，不应出现在声明里
        assert!(!ids.contains(&"deepseek-reasoner"));
        assert!(!ids.contains(&"deepseek-chat"));
    }

    #[test]
    fn config_uses_official_endpoint_and_id() {
        let config = config("sk-test");

        assert_eq!(config.base_url, BASE_URL);
        assert_eq!(config.id, ID);
        assert_eq!(config.reasoning_style, ReasoningStyle::DeepSeek);
        assert!(config.send_reasoning_content);
    }

    #[test]
    fn builds_a_provider() {
        let provider = provider("sk-test").unwrap();

        assert!(provider.supports_model(FLASH));
        assert!(provider.supports_model(V4_PRO));
    }
}
