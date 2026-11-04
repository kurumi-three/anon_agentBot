//! 文件系统的失败原因。

use std::error::Error;
use std::fmt;
use std::io;
use std::path::PathBuf;

/// 登记或读写文件时的失败原因。
#[derive(Debug)]
pub enum FileError {
    /// 同一个身份被登记了两次，但路径或默认内容不同 —— 同名不同物，必须报而不是悄悄覆盖。
    Conflict { id: String },
    /// 命名空间非法（空、含路径分隔符、`.` / `..`）。
    InvalidOwner { owner: String },
    /// 相对路径非法（空、绝对路径、含 `.` / `..` 组件）。
    InvalidPath { path: String },
    /// 建父目录失败。
    Create { path: PathBuf, source: io::Error },
    /// 读失败。
    Read { path: PathBuf, source: io::Error },
    /// 写失败（含原子写的临时文件与改名）。
    Write { path: PathBuf, source: io::Error },
}

impl fmt::Display for FileError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Conflict { id } => write!(
                formatter,
                "文件身份已被占用（{id}）：同一身份不能指向不同的路径或默认内容"
            ),
            Self::InvalidOwner { owner } => write!(
                formatter,
                "命名空间非法（{owner}）：不能为空，也不能含路径分隔符或 `.` / `..`"
            ),
            Self::InvalidPath { path } => write!(
                formatter,
                "文件路径非法（{path}）：必须是归属者目录下的相对路径，不能是绝对路径或含 `..`"
            ),
            Self::Create { path, source } => {
                write!(formatter, "创建目录失败（{}）：{source}", path.display())
            }
            Self::Read { path, source } => {
                write!(formatter, "读取文件失败（{}）：{source}", path.display())
            }
            Self::Write { path, source } => {
                write!(formatter, "写入文件失败（{}）：{source}", path.display())
            }
        }
    }
}

impl Error for FileError {
    fn source(&self) -> Option<&(dyn Error + 'static)> {
        match self {
            Self::Create { source, .. }
            | Self::Read { source, .. }
            | Self::Write { source, .. } => Some(source),
            Self::Conflict { .. } | Self::InvalidOwner { .. } | Self::InvalidPath { .. } => None,
        }
    }
}
