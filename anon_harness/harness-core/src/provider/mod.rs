//! 提供商层的宿主侧：装配器 + 注册表 + 需要进程/重依赖的内置后端。
//!
//! 契约在 [`harness_api::provider`]，可复用的文本基座在 [`harness_api::chat`]。
//!
//! ```text
//! 装配期（一次）  config.json → 注册表按 kind 查 Provider → load(spec) → ModelRef → 目录登记
//! 调用期（每次）  目录 get(key) → ModelRef::Llm → .complete(...)          ← 不再经过本模块
//! ```
//!
//! 提供商一旦出现在调用路径上，就会变成"每次调用过一次提供商"：要么重复加载权重，
//! 要么在里藏缓存状态。插件加后端两条路：实现能力 trait 登记进目录，或实现 [`Provider`]
//! 登记进提供商表、由宿主按配置调用。
//!
//! 宿主侧只保留装配、注册表与需要进程管理的后端（`llama` / `jev`）；基座与预设放
//! api 是因为插件依赖不到 bin crate。

mod assemble;
pub mod llama;
mod registry;

#[cfg(feature = "jev")]
pub mod jev;

use harness_api::chat::{Chat, ChatOptions, ChatSpec, REMOTE_TIMEOUT, read_env};
use harness_api::model::LlmModel;
use harness_api::provider::{LoadError, LoadSpec};
use serde::de::DeserializeOwned;

use harness_api::chat::deepseek::{
    DEFAULT_ENDPOINT, DEFAULT_MODEL, DIALECT, ENV_API_KEY, ENV_API_KEY_ALIAS,
};

pub use assemble::{LoadReport, assemble, assemble_with};
pub use harness_api::provider::{Provider, ProviderRegistry};
pub use registry::{DefaultProviderRegistry, PROVIDER_REGISTRY};

/// 把 [`LoadSpec`] 里的参数解析成强类型；没写参数视为全用默认值。
///
/// 服务的是宿主内置后端（`llama` / `jev`）的参数，不属于插件开发 API；
/// OpenAI 兼容服务商的通用参数解析在 `harness_api::chat` 里（预设装载用那一份）。
pub fn parse_params<T: DeserializeOwned + Default>(spec: &LoadSpec) -> Result<T, LoadError> {
    if !spec.has_params() {
        return Ok(T::default());
    }

    serde_json::from_str(&spec.params).map_err(|error| LoadError::Params {
        reason: error.to_string(),
    })
}

/// 模型名，默认 [`DEFAULT_MODEL`]。
pub const ENV_MODEL: &str = "HARNESS_MODEL";
/// 端点覆盖，默认 [`DEFAULT_ENDPOINT`]。
pub const ENV_ENDPOINT: &str = "HARNESS_ENDPOINT";
/// 思考模式开关（`enabled` 打开，默认关闭）。
pub const ENV_THINKING: &str = "HARNESS_THINKING";

/// 按环境变量装配生成模型；没配置密钥时返回 `None`（调用方保持目录里的默认件）。
///
/// 这是**配置缺省时的回退**：`config.json` 里写了 `llm` 槽位就以配置为准，
/// 没写才看环境变量 —— "开箱即用"（配了密钥就能聊）与"显式配置可覆盖"两者都在。
pub fn from_env() -> Option<&'static dyn LlmModel> {
    let api_key = read_env(ENV_API_KEY).or_else(|| read_env(ENV_API_KEY_ALIAS))?;

    let chat = Chat::new(ChatSpec {
        kind: "deepseek",
        dialect: &DIALECT,
        endpoint: read_env(ENV_ENDPOINT).unwrap_or_else(|| DEFAULT_ENDPOINT.to_string()),
        api_key,
        model: read_env(ENV_MODEL).unwrap_or_else(|| DEFAULT_MODEL.to_string()),
        options: ChatOptions {
            thinking: thinking_enabled(),
        },
        timeout: REMOTE_TIMEOUT,
    });

    // 与提供商装载同一手法：目录只存 `&'static`，进程期模型故意泄漏
    Some(Box::leak(Box::new(chat)))
}

/// 思考模式默认**关闭**：基础对话要的是快与省 token，而不是推理过程。
fn thinking_enabled() -> bool {
    read_env(ENV_THINKING)
        .is_some_and(|value| matches!(value.as_str(), "enabled" | "on" | "true" | "1" | "yes"))
}
