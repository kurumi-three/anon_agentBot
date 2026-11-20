//! 服务商预设：一行常量描述一家 OpenAI 兼容服务商。
//!
//! # 为什么是"数据"而不是"每家一个类型"
//!
//! 服务商之间的差异只有三处：端点、默认模型、密钥从哪个环境变量读。
//! 为每一家写一个 `XxxProvider` 类型，等于把同一段装载逻辑抄 N 遍 ——
//! 传输、鉴权、协议解析都已经在 [`super::Chat`] 里了，再抄只会多出 N 份要同步维护的代码。
//!
//! 于是 [`Preset`] 同时是**数据**（默认值）与**提供商**（[`Provider`] 实现）：
//! 每个预设是一个静态实例，注册进提供商表；加一家服务商 = 加一行静态常量。
//!
//! 方言差异（DeepSeek 的 `thinking`、llama.cpp 的模板参数）不在这里表达 ——
//! 那是 [`Dialect`](super::dialect::Dialect) 的职责，这里只引用它。

use crate::model::ModelRef;
use crate::provider::{LoadError, LoadSpec, Provider};

use super::deepseek;
use super::dialect::Dialect;
use super::{
    Chat, ChatParams, ChatSpec, ImageBudget, ModelOptions, REMOTE_TIMEOUT, parse_chat_params,
    read_env,
};

/// 一家 OpenAI 兼容服务商的默认配置。
pub struct Preset {
    /// 提供商名字（`Provider::kind`），也是模型的**身份名**。
    pub kind: &'static str,
    /// 默认端点；配置里的 `params.endpoint` 可覆盖。
    pub endpoint: &'static str,
    /// 默认模型名；配置里的 `params.model` 可覆盖。
    pub model: &'static str,
    /// 密钥环境变量（按顺序尝试）。
    pub env_keys: &'static [&'static str],
    /// 是否必须有密钥；本地服务（ollama）不需要。
    pub key_required: bool,
    /// 这一家的方言。
    pub dialect: &'static dyn Dialect,
    /// 模型收不收图片的默认规则；配置里的 `params.images` 显式声明优先。
    pub images_for: fn(&str) -> bool,
}

impl Provider for Preset {
    fn kind(&self) -> &'static str {
        self.kind
    }

    fn load(&self, spec: &LoadSpec) -> Result<ModelRef, LoadError> {
        let params: ChatParams = parse_chat_params(spec)?;

        // 密钥三级：配置 → 预设的环境变量。都没有就是配置错误，明确报出来
        // （不回退到降级件 —— 用户既然显式配了这个槽位，静默降级只会让人以为配好了）
        let api_key = params
            .api_key
            .map(|key| key.trim().to_string())
            .filter(|key| !key.is_empty())
            .or_else(|| self.env_keys.iter().find_map(|name| read_env(name)));

        if self.key_required && api_key.is_none() {
            return Err(LoadError::Backend {
                kind: self.kind.to_string(),
                reason: format!(
                    "未配置密钥：请在 params.apiKey 或环境变量 {} 里提供",
                    self.env_keys.join(" / ")
                ),
            });
        }

        let model = params.model.unwrap_or_else(|| self.model.to_string());
        let supports_images = params.images.unwrap_or_else(|| (self.images_for)(&model));
        let default_budget = ImageBudget::default();

        let chat = Chat::new(ChatSpec {
            kind: self.kind,
            dialect: self.dialect,
            endpoint: params.endpoint.unwrap_or_else(|| self.endpoint.to_string()),
            api_key: api_key.unwrap_or_default(),
            model,
            options: ModelOptions {
                reasoning: params.reasoning.unwrap_or_default(),
                max_tokens: params.max_tokens,
            },
            timeout: REMOTE_TIMEOUT,
            supports_images,
            image_budget: ImageBudget {
                max_images: params.max_images.unwrap_or(default_budget.max_images),
                max_bytes: params.max_image_bytes.unwrap_or(default_budget.max_bytes),
                ..default_budget
            },
        });

        // 进程期模型：与目录只存 `&'static` 对齐
        Ok(ModelRef::Llm(Box::leak(Box::new(chat))))
    }
}

// ── 内置预设 ─────────────────────────────────────────────────────────────
//
// 加一家服务商就是加一个静态实例 + 在 `PRESETS` 与 `registry::BUILTINS` 各列一次。
// 端点写的是**不带路径的 base**，路径由方言给（多数 `/chat/completions`）。

/// DeepSeek（方言差异：`thinking` 字段）。
pub static DEEPSEEK: Preset = Preset {
    kind: "deepseek",
    endpoint: deepseek::DEFAULT_ENDPOINT,
    model: deepseek::DEFAULT_MODEL,
    env_keys: &[deepseek::ENV_API_KEY, deepseek::ENV_API_KEY_ALIAS],
    key_required: true,
    dialect: &deepseek::DIALECT,
    images_for: deepseek::supports_images,
};

/// 阿里云百炼 DashScope 的 OpenAI 兼容模式（Qwen 系列）。
pub static QWEN: Preset = Preset {
    kind: "qwen",
    endpoint: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    model: "qwen-plus",
    env_keys: &["DASHSCOPE_API_KEY"],
    key_required: true,
    dialect: &super::dialect::OpenAi,
    images_for: |_model| false,
};

/// Moonshot（Kimi）。
pub static MOONSHOT: Preset = Preset {
    kind: "moonshot",
    endpoint: "https://api.moonshot.cn/v1",
    model: "moonshot-v1-8k",
    env_keys: &["MOONSHOT_API_KEY"],
    key_required: true,
    dialect: &super::dialect::OpenAi,
    images_for: |_model| false,
};

/// 智谱 GLM。
pub static ZHIPU: Preset = Preset {
    kind: "zhipu",
    endpoint: "https://open.bigmodel.cn/api/paas/v4",
    model: "glm-4-flash",
    env_keys: &["ZHIPU_API_KEY"],
    key_required: true,
    dialect: &super::dialect::OpenAi,
    images_for: |_model| false,
};

/// OpenRouter：一个端点转发多家模型。
pub static OPENROUTER: Preset = Preset {
    kind: "openrouter",
    endpoint: "https://openrouter.ai/api/v1",
    model: "openai/gpt-4o-mini",
    env_keys: &["OPENROUTER_API_KEY"],
    key_required: true,
    dialect: &super::dialect::OpenAi,
    images_for: |_model| false,
};

/// 本机 ollama：无需密钥，默认走 OpenAI 兼容端点。
pub static OLLAMA: Preset = Preset {
    kind: "ollama",
    endpoint: "http://127.0.0.1:11434/v1",
    model: "qwen3:0.6b",
    env_keys: &[],
    key_required: false,
    dialect: &super::dialect::OpenAi,
    images_for: |_model| false,
};

/// 全部内置预设（诊断与列举用）。
pub static PRESETS: &[&Preset] = &[&DEEPSEEK, &QWEN, &MOONSHOT, &ZHIPU, &OPENROUTER, &OLLAMA];
