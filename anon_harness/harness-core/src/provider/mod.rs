//! 提供商层的宿主侧：装配器 + 容器 + 需要进程/重依赖的内置后端。
//!
//! 契约在 [`harness_api::provider`]，可复用的文本基座在 [`harness_api::chat`]。
//!
//! ```text
//! 装配期（一次）  config.json → 容器 load(kind, spec) → ModelRef → 目录登记
//! 调用期（每次）  目录 get(key) → ModelRef::Llm → .complete(...)          ← 不再经过本模块
//! ```
//!
//! 提供商一旦出现在调用路径上，就会变成"每次调用过一次提供商"：要么重复加载权重，
//! 要么在里藏缓存状态。插件加后端两条路：实现能力 trait 登记进目录，或实现 [`Provider`]
//! 登记进提供商容器、由宿主按配置调用。
//!
//! 宿主侧只保留装配、容器与需要进程管理的后端（`llama`）；基座与预设放
//! api 是因为插件依赖不到 bin crate。

mod assemble;
mod container;
pub mod llama;
pub mod messages;

use harness_api::chat::{Chat, ChatSpec, ImageBudget, REMOTE_TIMEOUT, read_env};
use harness_api::model::LlmModel;
use harness_api::model::{ModelOptions, Reasoning};
use harness_api::provider::{LoadError, LoadSpec};
use serde::de::DeserializeOwned;

use harness_api::chat::deepseek::{
    DEFAULT_ENDPOINT, DEFAULT_MODEL, DIALECT, ENV_API_KEY, ENV_API_KEY_ALIAS,
};

pub use assemble::assemble;
pub use container::SERVICE;
pub use harness_api::provider::{Provider, ProviderService};

/// 从服务表取容器：宿主启动阶段与插件走的是同一条路、同一个实例。
pub fn service() -> Result<&'static dyn ProviderService, String> {
    let providers = unsafe { crate::service::get::<dyn ProviderService>() };

    providers.ok_or_else(|| "提供商容器不可用（服务表里没有 harness:provider）".to_string())
}

/// 把 [`LoadSpec`] 里的参数解析成强类型；没写参数视为全用默认值。
///
/// 服务的是宿主内置后端（`llama`）的参数，不属于插件开发 API；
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
/// 推理档位（`off` / `low` / `high` / `max`，也认 `true` / `false`）；缺省 `high`。
pub const ENV_REASONING: &str = "HARNESS_REASONING";
/// 输出上限（token）；缺省交给服务端的默认值。
pub const ENV_MAX_TOKENS: &str = "HARNESS_MAX_TOKENS";
/// 收不收图片的显式开关（`1` / `0`）；缺省按模型规则（如 `deepseek-flash` 收图）。
pub const ENV_IMAGES: &str = "HARNESS_IMAGES";

/// 按环境变量装配生成模型；没配置密钥时返回 `None`（调用方保持目录里的默认件）。
///
/// 这是**配置缺省时的回退**：`config.json` 里写了 `llm` 槽位就以配置为准，
/// 没写才看环境变量 —— "开箱即用"（配了密钥就能聊）与"显式配置可覆盖"两者都在。
pub fn from_env() -> Option<&'static dyn LlmModel> {
    let api_key = read_env(ENV_API_KEY).or_else(|| read_env(ENV_API_KEY_ALIAS))?;
    let model = read_env(ENV_MODEL).unwrap_or_else(|| DEFAULT_MODEL.to_string());
    let supports_images = read_flag(ENV_IMAGES)
        .unwrap_or_else(|| harness_api::chat::deepseek::supports_images(&model));

    let chat = Chat::new(ChatSpec {
        kind: "deepseek",
        dialect: &DIALECT,
        endpoint: read_env(ENV_ENDPOINT).unwrap_or_else(|| DEFAULT_ENDPOINT.to_string()),
        api_key,
        model,
        options: ModelOptions {
            reasoning: reasoning(),
            max_tokens: max_tokens(),
        },
        timeout: REMOTE_TIMEOUT,
        supports_images,
        image_budget: ImageBudget::default(),
    });

    // 与提供商装载同一手法：目录只存 `&'static`，进程期模型故意泄漏
    Some(Box::leak(Box::new(chat)))
}

/// 读一个布尔开关：`1/true/yes/on` 为真，`0/false/no/off` 为假，其它或缺失为 `None`。
fn read_flag(name: &str) -> Option<bool> {
    match read_env(name)?.to_ascii_lowercase().as_str() {
        "1" | "true" | "yes" | "on" => Some(true),
        "0" | "false" | "no" | "off" => Some(false),
        _ => None,
    }
}

/// 推理档位缺省 `high`：与 DeepSeek 服务端默认一致；要省就显式写 `off`。
fn reasoning() -> Reasoning {
    read_env(ENV_REASONING)
        .and_then(|value| Reasoning::parse(&value))
        .unwrap_or_default()
}

/// 输出上限缺省不设：交给服务端按模型与推理档位自己决定。
fn max_tokens() -> Option<u32> {
    read_env(ENV_MAX_TOKENS)?.parse().ok()
}
