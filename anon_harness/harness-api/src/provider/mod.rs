//! 提供商契约：声明 `kind`，把配置里的模型**装出来**（工厂），交给模型目录。
//!
//! # 与「模型」的分工
//!
//! 本模块只回答「怎么装」；装出来的实例登记在
//! [`ModelService`](crate::model::ModelService)（`harness:model`），调用期不再经过提供商。
//! 插件两条路都通：直接实现能力 trait 登记模型，或实现 [`Provider`] 登记进
//! [`ProviderService`]，由宿主按配置调用。
//!
//! # 提供商的「类型」
//!
//! 不按能力拆成 `LlmProvider` / `DecisionProvider` 多个 trait：每个跨 dylib 的 trait
//! 都要独立 vtable 与登记路径，容器还得同时接受几种 trait object。能力差异体现在
//! [`Provider::load`] 的产物 [`ModelRef`] 上（`Llm` / `Decision` / `Embedding`）——
//! 登记一条，装载后按变体分发。新增能力 = 给 `ModelRef` 加变体，并同批重建宿主与
//! 全部插件（开发阶段不递增 [`ABI_VERSION`](crate::ABI_VERSION)）。

use std::path::{Path, PathBuf};

use crate::NamespacedKey;
use crate::model::ModelRef;
use crate::service::ServiceInterface;

/// 一种模型家族的提供商：声明配置里的名字，并把模型装出来。
pub trait Provider: Send + Sync {
    fn kind(&self) -> &'static str;

    fn load(&self, spec: &LoadSpec) -> Result<ModelRef, LoadError>;
}

/// 一次装载的输入。
pub struct LoadSpec {
    /// 权重与模型自带的配置文件所在目录；远端后端（HTTP）没有目录，为 `None`。
    pub dir: Option<PathBuf>,
    /// 提供商自己的参数，**JSON 文本**；空串表示配置里没有参数。
    pub params: String,
}

impl LoadSpec {
    /// 是否带了参数。
    pub fn has_params(&self) -> bool {
        !self.params.trim().is_empty()
    }

    /// 取必需的模型目录：本地权重后端用它。
    ///
    /// 远端后端不调用 —— 这正是 `dir` 是 `Option` 的原因：
    /// "配置里少写一个字段"应当在**需要它的后端**那里报错，而不是让所有后端都被迫填一个无意义的目录。
    pub fn required_dir(&self, kind: &str) -> Result<&Path, LoadError> {
        let Some(dir) = self.dir.as_deref() else {
            return Err(LoadError::MissingDir {
                kind: kind.to_string(),
            });
        };

        if !dir.is_dir() {
            return Err(LoadError::NoDir {
                dir: dir.to_path_buf(),
            });
        }

        Ok(dir)
    }
}

/// 装载失败的原因。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum LoadError {
    /// 配置里的槽位名不认识。
    UnknownSlot { slot: String },
    /// 没有这个 `kind` 的提供商。
    UnknownKind { kind: String },
    /// 该后端需要模型目录，配置里却没写。
    MissingDir { kind: String },
    /// 配置指向的目录不存在或不是目录。
    NoDir { dir: PathBuf },
    /// 提供商自己的参数解析失败。
    Params { reason: String },
    /// 提供商报的失败：权重读不了、格式不对、远端拒绝……
    Backend { kind: String, reason: String },
    /// 装出来的能力与槽位要求不符 —— **配置写错了**（如把判别模型写进 `llm` 槽位）。
    Capability {
        slot: String,
        expected: &'static str,
        got: &'static str,
    },
    /// 登记之后模型仍然不可用 —— **配置声明与实际不符**。
    NotReady { slot: String, name: &'static str },
}

impl std::fmt::Display for LoadError {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::UnknownSlot { slot } => write!(formatter, "未知的模型槽位「{slot}」"),
            Self::UnknownKind { kind } => write!(formatter, "没有名为「{kind}」的提供商"),
            Self::MissingDir { kind } => {
                write!(formatter, "「{kind}」需要模型目录，但配置里没写 dir")
            }
            Self::NoDir { dir } => write!(formatter, "模型目录不存在（{}）", dir.display()),
            Self::Params { reason } => write!(formatter, "模型参数非法：{reason}"),
            Self::Backend { kind, reason } => {
                write!(formatter, "「{kind}」加载失败：{reason}")
            }
            Self::Capability {
                slot,
                expected,
                got,
            } => write!(
                formatter,
                "「{slot}」要的是 {expected} 能力，装出来的却是 {got}"
            ),
            Self::NotReady { slot, name } => write!(
                formatter,
                "「{slot}」登记的是 {name}，但它自报未就绪 —— 配置声明与实际不符"
            ),
        }
    }
}

impl std::error::Error for LoadError {}

/// 提供商容器：按 `kind` 登记与装载（服务身份 `harness:provider`）。
///
/// 与 [`ProxyService`](crate::proxy::ProxyService)、
/// [`ToolService`](crate::tool::ToolService) 同构：宿主内置一份容器并登记成服务，
/// 宿主与插件都经服务表取到**同一个实例**；插件登记与内置同名的 `kind` 即接替内置件，
/// 覆盖事实由实现打印出来，不让它静默发生。
///
/// # 统一装载入口
///
/// 调用方用 [`load`](Self::load) 一步取到 [`ModelRef`]，不必先 [`get`](Self::get)
/// 再把「没有这个 kind」各自翻译成 [`LoadError`]。[`get`](Self::get) 留给需要组合的
/// 插件（包一层再登记），常规路径只走 `load`。
pub trait ProviderService: Send + Sync {
    /// 登记一个提供商。`plugin` 是注册来源：插件名，或 core 注册内置件时的宿主名。
    ///
    /// 返回 `true` = 已接受（新增或接替同名）；`false` = 被拒（`kind` 为空）。
    /// 接替事实由实现打日志，不从返回值泄漏 —— 与
    /// [`ToolService::register`](crate::tool::ToolService::register) 同一条纪律。
    fn register(&self, provider: &'static dyn Provider, plugin: &'static str) -> bool;

    /// 按 `kind` 取提供商；未命中返回 `None`（给组合型插件用）。
    fn get(&self, kind: &str) -> Option<&'static dyn Provider>;

    /// 按 `kind` 装载：找到提供商后交给它装出 [`ModelRef`]。
    ///
    /// 未登记的 `kind` 统一在这里变成 [`LoadError::UnknownKind`] ——
    /// 调用方不必各自把 `get` 的 `None` 翻译一遍。默认实现已经够用，
    /// 有缓存或策略的容器实现可以覆写。
    fn load(&self, kind: &str, spec: &LoadSpec) -> Result<ModelRef, LoadError> {
        match self.get(kind) {
            Some(provider) => provider.load(spec),
            None => Err(LoadError::UnknownKind {
                kind: kind.to_string(),
            }),
        }
    }

    /// 已登记的 `kind`（已排序），用于诊断与列举（TUI 的后端选择器用它）。
    fn kinds(&self) -> Vec<String>;
}

impl ServiceInterface for dyn ProviderService + 'static {
    const NAME: NamespacedKey = NamespacedKey::new("harness", "provider");
}
