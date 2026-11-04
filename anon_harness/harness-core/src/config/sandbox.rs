//! `sandbox` 段：文件围栏与程序执行。

use std::path::PathBuf;

use harness_api::sandbox::SandboxMode;
use serde::{Deserialize, Serialize};

use super::error::Problem;
use super::exec::Exec;

/// `sandbox` 段（与 `models` 平级）。
///
/// 路径规则：`~` 展开到 `HOME` / `USERPROFILE`；相对路径相对数据目录解析。
/// 这一层只管**形状**：路径能不能落地（存在、是目录、不是符号链接）由
/// `PolicyResolver` 在启动时检查，两边都一次报全。
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", default)]
pub struct Sandbox {
    /// 模式：`read-only` / `workspace-write` / `danger-full-access`。
    pub mode: Mode,
    /// `workspace-write` 的写入边界；缺省为数据目录下的 [`WORKSPACE_DIR`]。
    pub workspace: Option<PathBuf>,
    /// 显式额外可写根；必须是存在的目录，不能是符号链接。
    pub additional_writable_roots: Vec<PathBuf>,
    /// 可选读拒绝名单；首版默认空（读全开）。
    pub read_deny: Vec<PathBuf>,
    /// 是否写审计日志（`sandbox/fs.jsonl`）。
    pub audit: bool,
    /// 程序执行后端的配置。
    pub exec: Exec,
}

impl Default for Sandbox {
    fn default() -> Self {
        Self {
            mode: Mode::WorkspaceWrite,
            // 显式写出 `workspace` 而不是留 `None`：模板由 `Default` 生成，
            // 这样模板里的字面值、结构体的默认值、实际落地的目录三者同源。
            workspace: Some(PathBuf::from("workspace")),
            additional_writable_roots: Vec::new(),
            read_deny: Vec::new(),
            audit: true,
            exec: Exec::default(),
        }
    }
}

impl Sandbox {
    /// 形状级校验（不碰文件系统）。
    pub fn validate(&self) -> Vec<Problem> {
        let mut problems = Vec::new();

        if matches!(&self.workspace, Some(path) if path.as_os_str().is_empty()) {
            problems.push(Problem::new(
                "sandbox",
                "workspace",
                "workspace 不能是空路径；要用默认工作区就整条省掉",
            ));
        }

        problems.extend(self.exec.validate());
        problems
    }
}

/// 沙箱模式（serde 形状；与契约层的 [`harness_api::sandbox::SandboxMode`] 同构）。
///
/// 单独一个类型是为了让契约层保持零 serde 依赖；转换发生在
/// [`crate::sandbox::PolicyResolver`] 构造时。
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum Mode {
    /// 只读。
    ReadOnly,
    /// 工作区可写。
    #[default]
    WorkspaceWrite,
    /// 不围栏。
    DangerFullAccess,
}

impl From<Mode> for SandboxMode {
    fn from(mode: Mode) -> Self {
        match mode {
            Mode::ReadOnly => Self::ReadOnly,
            Mode::WorkspaceWrite => Self::WorkspaceWrite,
            Mode::DangerFullAccess => Self::DangerFullAccess,
        }
    }
}
