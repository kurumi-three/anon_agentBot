//! 提供商层的实现侧：通用文本基座 + 各家方言 + 预设 + 注册表默认实现。
//!
//! 契约在 [`harness_api::provider`]（`Provider` / `LoadSpec` / `LoadError` / `ProviderRegistry`），
//! 这里只放**实现** —— 与 `harness-core/src/model` 对 `ModelService`、
//! `harness-core/src/event` 对 `EventService` 的分工完全同构。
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
//! # 文本后端的四层
//!
//! ```text
//! 预设（presets）     kind → 默认端点/模型/环境变量，一行一个服务商
//! 方言（dialect）     同一协议下各家的差异（thinking 字段、鉴权、路径、探活）
//! 基座（Chat）        协议 + 传输 + 编解码的骨架，实现 LlmModel
//! 预设装载            Preset 同时是 Provider：按配置 + 默认值装出 Chat
//! ```
//!
//! 换一个 OpenAI 兼容服务商 = 加一行预设常量；有方言差异才写一个 [`Dialect`] 实现。
//! 完全不同的后端（本地推理、私有协议）仍可以绕过基座，直接 `impl LlmModel`。
//!
//! # 消息转译
//!
//! 请求体与响应体的形状**不在契约层**：实现 [`LlmModel`] 的后端自己给出
//! `encode` / `decode`（见 [`harness_api::model::LlmModel`]）。
//! 基座已给出 OpenAI 兼容的那一份，方言只补差异。
//! 于是 harness 只认识 `Message` 与 `Reply`。

mod assemble;
mod deepseek;
mod registry;

pub mod chat;
pub mod llama;

#[cfg(feature = "jev")]
pub mod jev;

use harness_api::model::LlmModel;
use harness_api::provider::{LoadError, LoadSpec};
use serde::de::DeserializeOwned;

pub use assemble::{LoadReport, assemble, assemble_with};
pub use chat::{Chat, ChatOptions, ChatParams, ChatSpec};
pub use deepseek::{DEFAULT_ENDPOINT, DEFAULT_MODEL, DIALECT, ENV_API_KEY, ENV_API_KEY_ALIAS};
pub use harness_api::provider::{Provider, ProviderRegistry};
pub use registry::{DefaultProviderRegistry, PROVIDER_REGISTRY};

/// 把 [`LoadSpec`] 里的参数解析成强类型；没写参数视为全用默认值。
///
/// 放在 core 而不是 api：契约层零第三方依赖，不认识 `serde_json`。
/// 插件要结构化参数，自己依赖 `serde_json` 解析 `spec.params` 文本即可。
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
    let api_key = read(ENV_API_KEY).or_else(|| read(ENV_API_KEY_ALIAS))?;

    let chat = Chat::new(ChatSpec {
        kind: "deepseek",
        dialect: &DIALECT,
        endpoint: read(ENV_ENDPOINT).unwrap_or_else(|| DEFAULT_ENDPOINT.to_string()),
        api_key,
        model: read(ENV_MODEL).unwrap_or_else(|| DEFAULT_MODEL.to_string()),
        options: ChatOptions {
            thinking: thinking_enabled(),
        },
        timeout: chat::REMOTE_TIMEOUT,
    });

    // 与提供商装载同一手法：目录只存 `&'static`，进程期模型故意泄漏
    Some(Box::leak(Box::new(chat)))
}

/// 思考模式默认**关闭**：基础对话要的是快与省 token，而不是推理过程。
fn thinking_enabled() -> bool {
    read(ENV_THINKING)
        .is_some_and(|value| matches!(value.as_str(), "enabled" | "on" | "true" | "1" | "yes"))
}

/// 读一个环境变量；空白视作未设置。
pub(crate) fn read(name: &str) -> Option<String> {
    let value = std::env::var(name).ok()?.trim().to_string();

    if value.is_empty() { None } else { Some(value) }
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
