//! 提供商层的宿主侧：装配器 + 注册表 + 需要进程/重依赖的内置后端。
//!
//! 契约在 [`harness_api::provider`]（`Provider` / `LoadSpec` / `LoadError` / `ProviderRegistry`），
//! 可复用的文本基座在 [`harness_api::chat`]，这里只放**宿主自己的部分** ——
//! 与 `harness-core/src/model` 对 `ModelService`、`harness-core/src/event` 对 `EventService`
//! 的分工完全同构。
//!
//! ```text
//! 装配期（一次）  config.json → 注册表按 kind 查 Provider → load(spec) → ModelRef → 目录登记
//! 调用期（每次）  目录 get(key) → ModelRef::Llm → .complete(...)          ← 不再经过本模块
//! ```
//!
//! 这条分工是刻意的：提供商一旦出现在调用路径上，就会变成"每次调用过一次提供商" ——
//! 要么重复加载权重，要么在提供商里藏缓存状态，两者都更糟。
//!
//! 插件要给宿主加后端有两条路：实现能力 trait 后登记进目录（模型已在手），
//! 或实现 [`Provider`] 后登记进提供商表、**由宿主按配置调用**（需要按 `dir` / `params` 装载）。
//!
//! # 文本后端的四层（基座在 `harness-api`）
//!
//! ```text
//! harness-api/src/chat/    预设 / 方言 / 基座 / 装载 —— 插件也能复用
//! harness-core/src/provider/
//!   assemble / registry    宿主侧：按配置装配、注册表
//!   llama                  内置本地后端（进程管理留在宿主）
//!   jev                    内置判别后端（--features jev）
//! ```
//!
//! 基座与预设放在契约层是刻意的：`harness-core` 是 bin crate，插件依赖不到；
//! 若基座只在宿主里，插件写一个 OpenAI 兼容后端就得把传输与协议解析再抄一遍。
//! 宿主侧只保留"装配"与"需要进程/重依赖的内置后端"。
//!
//! # 消息转译
//!
//! 请求体与响应体的形状**不在契约层**：实现 [`LlmModel`] 的后端自己给出
//! `encode` / `decode`（见 [`harness_api::model::LlmModel`]）。
//! 基座已给出 OpenAI 兼容的那一份，方言只补差异。
//! 于是 harness 只认识 `Message` 与 `Reply`。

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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn params_deserialize_into_the_providers_own_type() {
        #[derive(Debug, Default, PartialEq, serde::Deserialize)]
        #[serde(rename_all = "camelCase", default)]
        struct JevParams {
            dtype: String,
            max_len: usize,
        }

        let missing = LoadSpec {
            dir: Some(std::path::PathBuf::from("/models/jev")),
            params: String::new(),
        };
        assert_eq!(
            parse_params::<JevParams>(&missing).expect("没写参数应当用默认值"),
            JevParams::default()
        );

        let given = LoadSpec {
            dir: Some(std::path::PathBuf::from("/models/jev")),
            params: r#"{"dtype":"f32","maxLen":512}"#.to_string(),
        };
        assert_eq!(
            parse_params::<JevParams>(&given).expect("参数应当能解析"),
            JevParams {
                dtype: "f32".to_string(),
                max_len: 512,
            }
        );

        let broken = LoadSpec {
            dir: Some(std::path::PathBuf::from("/models/jev")),
            params: r#"{"maxLen":"不是数字"}"#.to_string(),
        };
        assert!(matches!(
            parse_params::<JevParams>(&broken),
            Err(LoadError::Params { .. })
        ));
    }

    #[test]
    fn a_blank_params_string_counts_as_missing() {
        let blank = LoadSpec {
            dir: None,
            params: "   ".to_string(),
        };

        assert_eq!(
            parse_params::<serde_json::Value>(&blank).expect("空白应当视为没写"),
            serde_json::Value::default()
        );
    }
}
