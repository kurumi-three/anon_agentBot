//! Anthropic 兼容 Messages 提供商（DeepSeek 的 `/anthropic` 路径）。
//!
//! 与 [`crate::provider::llama`] 同一职责：把配置翻译成 api crate 里的后端实例。
//! 协议族的实现住在 [`harness_api::chat::messages`]，这里只管装 —— 宿主侧不解释协议形状。

use std::time::Duration;

use harness_api::chat::ImageBudget;
use harness_api::chat::REMOTE_TIMEOUT;
use harness_api::chat::messages::{Messages, MessagesSpec};
use harness_api::model::{ModelOptions, ModelRef, Reasoning};
use harness_api::provider::{LoadError, LoadSpec, Provider};
use serde::Deserialize;

/// 提供商名字，也是模型的**身份名**。
pub const KIND: &str = "deepseek-messages";

/// 默认基础地址：DeepSeek 的 Anthropic 兼容根。
pub const DEFAULT_ENDPOINT: &str = "https://api.deepseek.com/anthropic";

/// 默认模型名。
pub const DEFAULT_MODEL: &str = "deepseek-flash";

/// 密钥环境变量（按顺序尝试）。
pub const ENV_KEYS: &[&str] = &["DEEPSEEK_API_KEY", "HARNESS_API_KEY"];

/// 一次请求的时限：与远端 OpenAI 兼容后端一致（都是云端 HTTP）。
const TIMEOUT: Duration = REMOTE_TIMEOUT;

/// 注册进提供商容器的静态实例。
pub static PROVIDER: MessagesProvider = MessagesProvider;

/// Messages 提供商。
pub struct MessagesProvider;

impl Provider for MessagesProvider {
    fn kind(&self) -> &'static str {
        KIND
    }

    fn load(&self, spec: &LoadSpec) -> Result<ModelRef, LoadError> {
        let params: Params = super::parse_params(spec)?;

        // 密钥两级：配置 → 环境变量。都没有是配置错误，明确报出来（与预设同一判据）
        let api_key = params
            .api_key
            .map(|key| key.trim().to_string())
            .filter(|key| !key.is_empty())
            .or_else(|| {
                ENV_KEYS
                    .iter()
                    .find_map(|name| harness_api::chat::read_env(name))
            });

        let Some(api_key) = api_key else {
            return Err(LoadError::Backend {
                kind: KIND.to_string(),
                reason: format!(
                    "未配置密钥：请在 params.apiKey 或环境变量 {} 里提供",
                    ENV_KEYS.join(" / ")
                ),
            });
        };

        let endpoint = params
            .endpoint
            .unwrap_or_else(|| DEFAULT_ENDPOINT.to_string());
        let default_budget = ImageBudget::default();
        // Files API 与消息请求共用同一个基础地址；开关关掉时图片一律 base64
        let files = params.files.unwrap_or(false).then(|| endpoint.clone());

        let messages = Messages::new(MessagesSpec {
            kind: KIND,
            endpoint,
            api_key,
            model: params.model.unwrap_or_else(|| DEFAULT_MODEL.to_string()),
            options: ModelOptions {
                reasoning: params.reasoning.unwrap_or_default(),
                max_tokens: params.max_tokens,
            },
            timeout: TIMEOUT,
            supports_images: params.images.unwrap_or(true),
            image_budget: ImageBudget {
                max_images: params.max_images.unwrap_or(default_budget.max_images),
                max_bytes: params.max_image_bytes.unwrap_or(default_budget.max_bytes),
                ..default_budget
            },
            files,
        });

        // 进程期模型：与目录只存 `&'static` 对齐
        Ok(ModelRef::Llm(Box::leak(Box::new(messages))))
    }
}

/// 配置参数：与 OpenAI 兼容预设同形（`apiKey` / `model` / `endpoint` / `reasoning` / `maxTokens`），
/// 另有图片相关三项。
///
/// 推理档位能写但**当前不生效**（Messages 后端的 thinking 签名回放还没做），
/// 解析它是为了让同一份配置在两条协议族之间可以原样复制。
#[derive(Debug, Default, Deserialize)]
#[serde(rename_all = "camelCase", default)]
struct Params {
    api_key: Option<String>,
    model: Option<String>,
    endpoint: Option<String>,
    reasoning: Option<Reasoning>,
    max_tokens: Option<u32>,
    /// 这条路线收不收图片输入；缺省 `true`（Messages 协议有图片 block）。
    images: Option<bool>,
    /// 是否启用 Files API（图片上传成 `file_id`）；缺省 `false`（图片走 base64）。
    files: Option<bool>,
    /// 请求级图片预算：一次请求最多带几张。
    max_images: Option<usize>,
    /// 请求级图片预算：base64 总量上限（字节）。
    max_image_bytes: Option<usize>,
}
