//! DeepSeek 方言：与标准 OpenAI 兼容协议相比，只多一个 `thinking` 字段。
//!
//! 客户端本体（传输、协议、编解码）在 [`crate::chat`]，本模块只放
//! **这一家的差异**：
//!
//! | 差异 | 落点 |
//! | --- | --- |
//! | 请求体的 `thinking.type` | [`DeepSeekDialect::extend_request`] |
//! | 请求带工具时回传 `reasoning_content` | [`DeepSeekDialect::echo_reasoning`] |
//! | 响应里的 `reasoning_content` | 协议层已覆盖（OpenAI 兼容形状） |
//! | 空正文的原因解释 | 协议层已覆盖（按 `finish_reason` 分开说） |
//!
//! 思考模式回传规则（官方文档）：请求**带 `tools`** 时，历史轮次的 `reasoning_content`
//! 必须全部回传，否则 400；不带 `tools` 时即使传了也会被忽略。
//!
//! 预设（端点 / 默认模型 / 密钥环境变量）在 [`crate::chat::presets`]。
//!
//! 放在契约层而不是宿主：插件如果想加一家"像 DeepSeek 一样多一个字段"的服务商，
//! 照着本模块写一个 `Dialect` 即可，不必自己重实现传输与协议。

use serde_json::{Map, Value, json};

use crate::chat::Dialect;
use crate::model::ModelOptions;

/// 官方端点（不含路径）。
pub const DEFAULT_ENDPOINT: &str = "https://api.deepseek.com";
/// 默认模型（官方可选值之一）。
pub const DEFAULT_MODEL: &str = "deepseek-flash";
/// 密钥（首选）。
pub const ENV_API_KEY: &str = "DEEPSEEK_API_KEY";
/// 密钥（兼容别名）。
pub const ENV_API_KEY_ALIAS: &str = "HARNESS_API_KEY";

/// 模型收不收图片输入（OpenAI 兼容 Chat Completions 的视觉能力）。
///
/// 官方文档：`deepseek-flash` 在文本之外接收图片（content 块数组 + data URL）；
/// `deepseek-v4-pro` 不支持图片；旧名 `deepseek-v4-flash-vision-exp` 由 Flash 承接。
/// 配置里的 `params.images` 可以显式覆盖这条默认规则。
pub fn supports_images(model: &str) -> bool {
    model == "deepseek-flash"
        || model.starts_with("deepseek-flash-")
        || model.starts_with("deepseek-v4-flash")
}

/// DeepSeek 的方言。
pub struct DeepSeekDialect;

impl Dialect for DeepSeekDialect {
    /// 思考模式与强度：`thinking.type` 开关 + `reasoning_effort`（`low` / `high` / `max`）。
    ///
    /// 官方文档把强度写成 `reasoning_effort`，缺省即 `high`；关闭时只发
    /// `thinking.type = disabled`，不发强度（两者同时出现没有意义）。
    fn extend_request(&self, body: &mut Map<String, Value>, options: &ModelOptions) {
        let kind = if options.reasoning.enabled() {
            "enabled"
        } else {
            "disabled"
        };

        body.insert("thinking".to_string(), json!({ "type": kind }));

        if let Some(effort) = options.reasoning.effort() {
            body.insert("reasoning_effort".to_string(), json!(effort));
        }
    }

    /// 带工具的请求必须回传 `reasoning_content`，这是 DeepSeek 思考模式的硬规则。
    fn echo_reasoning(&self) -> bool {
        true
    }
}

/// 方言实例：预设表与测试都引用它。
pub static DIALECT: DeepSeekDialect = DeepSeekDialect;
