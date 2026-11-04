//! 配置层的失败原因与校验问题。
//!
//! 一条原则：**读出来的配置就是校验过的配置**。取值不合法在加载阶段就被拦住，
//! 并一次列出全部问题；业务侧（如 `PolicyResolver`）只再做它自己那层的落地检查
//! （目录是否存在、能否创建），同样一次报全。

use std::error::Error;
use std::fmt;
use std::io;
use std::path::PathBuf;

use harness_api::config::FileError;

/// 配置层失败。
#[derive(Debug)]
pub enum ConfigError {
    /// 三个来源都没有：无法定位家目录。
    NoHome,
    /// 建数据目录失败（权限、只读挂载、同名文件占位……）。
    Create { path: PathBuf, source: io::Error },
    /// 文件层失败（登记冲突、未登记、路径越界、读写）。
    Files(FileError),
    /// 内容不是合法 JSON，或字段类型对不上。
    Parse {
        path: PathBuf,
        source: serde_json::Error,
    },
    /// 文件里的版本 / 用途标识对不上 —— 不猜、不迁移、不覆盖。
    Unsupported { path: PathBuf, found: String },
    /// 取值不合法（一次给全，不是只报第一个）。
    Invalid {
        path: PathBuf,
        problems: Vec<Problem>,
    },
}

impl From<FileError> for ConfigError {
    fn from(error: FileError) -> Self {
        Self::Files(error)
    }
}

impl fmt::Display for ConfigError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::NoHome => write!(
                formatter,
                "找不到家目录：请设置 HARNESS_HOME，或设置 HOME（Windows 上为 USERPROFILE）"
            ),
            Self::Create { path, source } => {
                write!(
                    formatter,
                    "创建数据目录失败（{}）：{source}",
                    path.display()
                )
            }
            Self::Files(error) => write!(formatter, "{error}"),
            Self::Parse { path, source } => {
                write!(formatter, "解析配置失败（{}）：{source}", path.display())
            }
            Self::Unsupported { path, found } => write!(
                formatter,
                "文件版本不受支持（{}）：{found}；不猜、不迁移，也不覆盖原文件",
                path.display()
            ),
            Self::Invalid { path, problems } => {
                writeln!(formatter, "配置取值不合法（{}）：", path.display())?;

                for problem in problems {
                    writeln!(formatter, "  - {problem}")?;
                }

                Ok(())
            }
        }
    }
}

impl Error for ConfigError {
    fn source(&self) -> Option<&(dyn Error + 'static)> {
        match self {
            Self::Create { source, .. } => Some(source),
            Self::Files(error) => Some(error),
            Self::Parse { source, .. } => Some(source),
            Self::NoHome | Self::Unsupported { .. } | Self::Invalid { .. } => None,
        }
    }
}

/// 一条取值问题：段路径 + 段内字段 + 人话说明。
///
/// `field` 是 `String` 而不是 `&'static str`：`models` 段的字段要带上槽位名
/// （`llm.kind`），那是运行时才知道的。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Problem {
    /// 段在配置里的路径，如 `sandbox.exec`。
    pub section: &'static str,
    /// 段内字段，如 `backend` / `llm.kind`。
    pub field: String,
    /// 说明。
    pub message: String,
}

impl Problem {
    /// 构造一条问题。
    pub fn new(
        section: &'static str,
        field: impl Into<String>,
        message: impl Into<String>,
    ) -> Self {
        Self {
            section,
            field: field.into(),
            message: message.into(),
        }
    }
}

impl fmt::Display for Problem {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            formatter,
            "{}.{}：{}",
            self.section, self.field, self.message
        )
    }
}
