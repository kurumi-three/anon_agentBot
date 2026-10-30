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

/// 提供商注册表：按 `kind` 登记与取用（服务身份 `harness:provider`）。
///
/// 表语义与启动代理表一致：**key 是名字，同名覆盖**（一种 `kind` 同时只有一个提供商在位）。
/// 插件注册与内置同名的 `kind` 即接替内置件 —— 覆盖事实会由宿主打印出来，不让它静默发生。
pub trait ProviderRegistry: Send + Sync {
    /// 按 [`Provider::kind`] 登记；同 `kind` 已存在时**接替**它。
    ///
    /// 返回 `true` 表示新增，`false` 表示接替了已注册的同名提供商。
    fn register(&self, provider: &'static dyn Provider) -> bool;

    /// 按 `kind` 取提供商。
    fn get(&self, kind: &str) -> Option<&'static dyn Provider>;

    /// 已登记的 `kind`（已排序），用于诊断与日志。
    fn kinds(&self) -> Vec<String>;
}

impl ServiceInterface for dyn ProviderRegistry + 'static {
    const NAME: NamespacedKey = NamespacedKey::new("harness", "provider");
}
