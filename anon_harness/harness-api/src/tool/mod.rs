//! 工具契约：模型可调用的动作，按名字登记与取用（服务身份 `harness:tool`）。
//!
//! 结构与 [`crate::proxy`] 同构：容器（[`ToolService`]）维护一张表，成员（[`Tool`]）是
//! `&'static` 静态量，宿主只负责登记与转发调用 —— 工具业务全部归提供方。
//!
//! 与启动代理的三处刻意差异：
//!
//! - **名字要合法**：工具名会进 OpenAI 兼容请求体的 `function.name`，字符集与长度受协议
//!   约束（实现侧负责校验，见 `harness-core/src/tool`）；
//! - **执行带上下文**：沙箱策略是会话级的，工具是进程级静态量，策略只能随调用传入
//!   （[`ToolContext`]）；
//! - **能枚举**：构建请求体需要一份排序稳定的清单，所以多一个 [`ToolService::list`]。
//!
//! # 边界纪律
//!
//! - 文件与进程访问一律走 `harness:fs` / `harness:exec`，工具不直接碰 `std::fs`；
//! - 被拒 / 失败的工具**不终止轮**：原因作为 [`ToolOutcome::Failed`] 回到模型，由模型改道；
//! - 事件（`ToolCallRequested` 门禁、`ToolResult` 结果）由循环发出，容器不参与派发。

use crate::NamespacedKey;
use crate::agent::{StepId, TurnId};
use crate::context::message::ImagePart;
use crate::sandbox::SandboxPolicy;
use crate::service::ServiceInterface;

/// 一个可被模型调用的工具。
///
/// 与 [`crate::proxy::Proxy`] 同形：`name()` 是身份（表 key），实现是 `&'static` 静态量。
pub trait Tool: Send + Sync {
    /// 模型可见名：表 key，也是模型回传时的匹配依据。
    ///
    /// 只能是 ASCII 字母、数字、下划线、连字符，最长 64 字节 —— 与 OpenAI 兼容协议的
    /// `function.name` 约束一致。非法名字在登记时被拒。
    fn name(&self) -> &'static str;

    /// 给模型看的一句话说明；空串合法（不推荐）。
    fn description(&self) -> &'static str;

    /// 参数 JSON Schema 文本；空串表示无参数。
    ///
    /// 契约层不认识 JSON（零第三方依赖），拼装与解析由使用方（`chat` / 工具自己）做 ——
    /// 与 [`crate::provider::LoadSpec::params`] 是同一条规律。
    fn parameters(&self) -> &'static str;

    /// 执行一次。
    ///
    /// `arguments` 是模型给的**原始 JSON 文本**（`ToolCall::function.arguments`），
    /// 不预解析；`context` 带本次调用的沙箱策略与轮步定位。
    fn execute(&self, arguments: &str, context: &ToolContext) -> ToolOutcome;
}

/// 执行一次的上下文：由循环（会话）构造，工具只读。
///
/// 只以引用形式过 dylib 边界，两侧编译同一份定义、同一工具链 —— 与项目其他跨边界类型
/// 同一条前提（[`SandboxPolicy`] 本身不是 `#[repr(C)]`，这里不为它单独造镜像）。
#[derive(Debug, Clone, Copy)]
pub struct ToolContext<'a> {
    /// 轮号（诊断与审计用）。
    pub turn: TurnId,
    /// 步号。
    pub step: StepId,
    /// 本次调用的沙箱策略。文件 / 执行工具必须原样传给 `harness:fs` / `harness:exec`。
    pub policy: &'a SandboxPolicy,
    /// 当前模型路线收不收图片输入。
    ///
    /// 收图时工具才值得把图片字节读进结果（`page_render` / `read_image`）；
    /// 不收时省掉这份内存与模型请求的体积。
    pub accepts_images: bool,
}

/// 执行结果。
///
/// 与 [`crate::context::event::ToolResult`] 刻意分开：那个是**事件**（带轮步定位、走事件
/// 总线），这个是**返回值**（工具直接给出）。合并会让事件层绑死工具实现。
///
/// # ⚠ 跨边界纪律
///
/// 它会以值的形式过 dylib 边界，**判别式是 ABI 的一部分**：变体增删/重排是破环变更，
/// 必须同批重建宿主与全部插件（开发阶段不递增 [`crate::ABI_VERSION`]，与
/// [`crate::model::ModelRef`] 同一条纪律）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ToolOutcome {
    /// 成功，正文与（可选的）图片一起给模型。
    Ok {
        /// 正文。
        text: String,
        /// 随结果进入模型的图片。
        images: Vec<ImagePart>,
    },
    /// 失败 / 被拒，正文是原因，由循环翻成 `is_error = true` 的结果。
    Failed(String),
}

impl ToolOutcome {
    /// 成功结果（纯文本）。
    pub fn ok(content: impl Into<String>) -> Self {
        Self::Ok {
            text: content.into(),
            images: Vec::new(),
        }
    }

    /// 成功结果（正文 + 图片）。
    pub fn ok_with_images(content: impl Into<String>, images: Vec<ImagePart>) -> Self {
        Self::Ok {
            text: content.into(),
            images,
        }
    }

    /// 失败结果（工具抛错、参数非法、服务缺失、被拒等）。
    pub fn failed(content: impl Into<String>) -> Self {
        Self::Failed(content.into())
    }

    /// 是否失败。
    pub fn is_error(&self) -> bool {
        matches!(self, Self::Failed(_))
    }

    /// 正文：成功是输出，失败是原因。
    pub fn content(&self) -> &str {
        match self {
            Self::Ok { text, .. } | Self::Failed(text) => text,
        }
    }

    /// 随结果进入模型的图片（失败结果恒为空）。
    pub fn images(&self) -> &[ImagePart] {
        match self {
            Self::Ok { images, .. } => images,
            Self::Failed(_) => &[],
        }
    }
}

/// 工具容器（对标 [`crate::proxy::ProxyService`]）。
pub trait ToolService: Send + Sync {
    /// 登记一个工具。`plugin` 是注册来源：插件名，或 core 注册内置件时的宿主名。
    ///
    /// 返回 `true` = 已接受（新增或接替同名）；`false` = 被拒（名字非法）。
    /// 接替事实由实现打日志，不从返回值泄漏 —— 与 [`crate::provider::ProviderService::register`]
    /// 的"谁在位要看得见"是同一条纪律。
    fn register(&self, tool: &'static dyn Tool, plugin: &'static str) -> bool;

    /// 按名字取工具；未命中返回 `None`（调用方负责把它变成失败结果，别 panic）。
    fn get(&self, name: &str) -> Option<&'static dyn Tool>;

    /// 全部工具，**按名字排序**：请求体必须可复现，否则缓存与诊断都不稳定。
    fn list(&self) -> Vec<&'static dyn Tool>;
}

impl ServiceInterface for dyn ToolService + 'static {
    const NAME: NamespacedKey = NamespacedKey::new("harness", "tool");
}
