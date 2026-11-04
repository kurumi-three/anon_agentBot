//! 文件契约：**所有文件操作的唯一出入口**。
//!
//! 工具层与插件不直接碰 `std::fs` —— 只有一个出入口才能统一围栏、审计，
//! 也才能在后续换实现（虚拟 FS / 远程 FS）时不改调用方。
//!
//! # 两条使用纪律
//!
//! 1. **工具层必须显式传 `policy`**：`None` 只用于宿主内部/无会话调用的回退；
//! 2. **首版不做 `edit` / `patch`**：工具层用 `read + write` 组合。给本 trait
//!    加方法即 `ABI_VERSION + 1`（方法就是 vtable 槽位），所以方法集首版定完再发布。
//!
//! # 围栏范围
//!
//! 只有**变更**受围栏（写、删、改名、建目录）；读取与观察默认不围栏，
//! 由部署侧的 `readDeny` 名单兜底（见 `docs/sandbox.md` 的威胁模型）。

use std::fmt;
use std::path::{Path, PathBuf};
use std::time::SystemTime;

use super::SandboxMode;
use super::SandboxPolicy;
use crate::NamespacedKey;
use crate::service::ServiceInterface;

/// 文件操作接口。实现必须 `Send + Sync`：服务句柄存在全局表里，可被任意线程取用。
pub trait FileSystem: Send + Sync {
    /// 读文本（UTF-8）。
    fn read_text(&self, path: &Path, policy: Option<&SandboxPolicy>) -> Result<String, FsError>;

    /// 读原始字节。
    fn read_bytes(&self, path: &Path, policy: Option<&SandboxPolicy>) -> Result<Vec<u8>, FsError>;

    /// 原子写文本（同目录临时文件 + 改名）。
    fn write_text(
        &self,
        path: &Path,
        content: &str,
        policy: Option<&SandboxPolicy>,
    ) -> Result<(), FsError>;

    /// 原子写原始字节。
    fn write_bytes(
        &self,
        path: &Path,
        content: &[u8],
        policy: Option<&SandboxPolicy>,
    ) -> Result<(), FsError>;

    /// 建目录（`create_dir_all` 语义：中间层级一并创建）。
    fn create_dir(&self, path: &Path, policy: Option<&SandboxPolicy>) -> Result<(), FsError>;

    /// 删文件。
    fn remove_file(&self, path: &Path, policy: Option<&SandboxPolicy>) -> Result<(), FsError>;

    /// 删目录（非空目录拒绝，避免误删整棵工作区）。
    fn remove_dir(&self, path: &Path, policy: Option<&SandboxPolicy>) -> Result<(), FsError>;

    /// 改名 / 移动：**两端都受围栏**。
    fn rename(&self, from: &Path, to: &Path, policy: Option<&SandboxPolicy>)
    -> Result<(), FsError>;

    /// 元数据（不跟随符号链接：要能看清它本身是不是链接）。
    fn stat(&self, path: &Path) -> Result<FsMetadata, FsError>;

    /// 列目录（只列一层，不递归）。
    fn list(&self, path: &Path) -> Result<Vec<FsEntry>, FsError>;
}

impl ServiceInterface for dyn FileSystem + 'static {
    const NAME: NamespacedKey = NamespacedKey::new("harness", "fs");
}

/// 文件操作错误。
///
/// [`FsError::Denied`] 是**结构化拒绝**：带上有效模式与目标路径，工具层据此渲染
/// 「被沙箱拒绝」而不是「命令本身失败」。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum FsError {
    /// 被围栏拒绝。
    Denied {
        /// 生效的模式。
        mode: SandboxMode,
        /// 被拒的目标路径。
        path: PathBuf,
        /// 拒绝原因（中文，可直接展示给模型/用户）。
        reason: String,
    },
    /// 目标不存在。
    NotFound {
        /// 目标路径。
        path: PathBuf,
    },
    /// 路径本身非法（空路径、非 UTF-8 文件名、可写根本身不合规……）。
    InvalidPath {
        /// 目标路径。
        path: PathBuf,
        /// 具体原因。
        reason: String,
    },
    /// 其它 I/O 失败。
    Io {
        /// 目标路径。
        path: PathBuf,
        /// 系统错误文本。
        reason: String,
    },
}

impl FsError {
    /// 构造一次拒绝。
    pub fn denied(mode: SandboxMode, path: impl Into<PathBuf>, reason: impl Into<String>) -> Self {
        Self::Denied {
            mode,
            path: path.into(),
            reason: reason.into(),
        }
    }

    /// 目标路径（所有变体都有）。
    pub fn path(&self) -> &Path {
        match self {
            Self::Denied { path, .. }
            | Self::NotFound { path }
            | Self::InvalidPath { path, .. }
            | Self::Io { path, .. } => path,
        }
    }

    /// 是否被围栏拒绝。
    pub fn is_denied(&self) -> bool {
        matches!(self, Self::Denied { .. })
    }
}

impl fmt::Display for FsError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Denied { mode, path, reason } => {
                write!(
                    formatter,
                    "沙箱拒绝（{mode}）：{} —— {reason}",
                    path.display()
                )
            }
            Self::NotFound { path } => write!(formatter, "目标不存在：{}", path.display()),
            Self::InvalidPath { path, reason } => {
                write!(formatter, "路径非法（{}）：{reason}", path.display())
            }
            Self::Io { path, reason } => {
                write!(formatter, "文件操作失败（{}）：{reason}", path.display())
            }
        }
    }
}

impl std::error::Error for FsError {}

/// 文件 / 目录元数据。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FsMetadata {
    /// 查询的路径。
    pub path: PathBuf,
    /// 是否普通文件。
    pub is_file: bool,
    /// 是否目录。
    pub is_dir: bool,
    /// 是否符号链接（不跟随）。
    pub is_symlink: bool,
    /// 字节数（目录上是平台相关的目录项大小）。
    pub len: u64,
    /// 修改时间；平台不支持时为空。
    pub modified: Option<SystemTime>,
}

/// 目录项。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FsEntry {
    /// 文件名（不含路径）。
    pub name: String,
    /// 完整路径（父路径 + 文件名）。
    pub path: PathBuf,
    /// 是否目录（不跟随符号链接）。
    pub is_dir: bool,
    /// 字节数（目录上为 0）。
    pub len: u64,
}
