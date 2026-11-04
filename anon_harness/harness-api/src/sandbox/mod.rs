//! 沙箱契约：策略、文件能力与程序执行能力。
//!
//! 三条线共用同一套策略：
//!
//! | 出入口 | 契约 | 默认实现 |
//! | --- | --- | --- |
//! | 文件操作 | [`fs::FileSystem`] | 宿主 `harness-core/src/sandbox/fs/` |
//! | 程序执行 | [`exec::SandboxRunner`] | 宿主 `harness-core/src/sandbox/exec/` |
//! | 策略 | [`SandboxPolicy`] / [`writable_roots`] | 调用方逐次携带 |
//!
//! 文件围栏是进程内策略检查；程序执行是内核边界（bwrap / Landlock / 受限令牌）。
//! 两者消费同一个 [`SandboxPolicy`]，可写根由 [`writable_roots`] 单一真源派生。
//!
//! 完整设计见仓库 `docs/sandbox.md`。

pub mod exec;
pub mod fs;

use std::fmt;
use std::path::PathBuf;

/// 沙箱模式。
///
/// 词汇与 DSH 保持一致（`read-only` / `workspace-write` / `danger-full-access`），
/// 便于配置、错误信息与后续文档对齐。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum SandboxMode {
    /// 只读：不围栏读取，拒绝一切文件变更。
    ReadOnly,
    /// 工作区可写（默认）：工作区、显式额外根与平台临时区可写，其余拒绝。
    WorkspaceWrite,
    /// 不围栏：文件围栏与执行隔离都不生效。
    DangerFullAccess,
}

impl SandboxMode {
    /// 配置与审计里使用的规范名称。
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::ReadOnly => "read-only",
            Self::WorkspaceWrite => "workspace-write",
            Self::DangerFullAccess => "danger-full-access",
        }
    }

    /// 从规范名称解析；不认识的写法返回 `None`（调用方负责报错，不静默降级）。
    pub fn parse(text: &str) -> Option<Self> {
        match text {
            "read-only" => Some(Self::ReadOnly),
            "workspace-write" => Some(Self::WorkspaceWrite),
            "danger-full-access" => Some(Self::DangerFullAccess),
            _ => None,
        }
    }
}

impl fmt::Display for SandboxMode {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(self.as_str())
    }
}

/// 一次调用携带的沙箱策略。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SandboxPolicy {
    /// 模式：决定围栏宽严。
    pub mode: SandboxMode,
    /// `workspace-write` 的写入边界；会话不可变 cwd 就落在这里。
    pub workspace_root: PathBuf,
    /// 显式额外可写根；`read-only` 下不生效。
    pub additional_writable_roots: Vec<PathBuf>,
}

impl SandboxPolicy {
    /// 用模式与工作区根构造，不带额外可写根。
    pub fn new(mode: SandboxMode, workspace_root: impl Into<PathBuf>) -> Self {
        Self {
            mode,
            workspace_root: workspace_root.into(),
            additional_writable_roots: Vec::new(),
        }
    }

    /// 只读策略。
    pub fn read_only(workspace_root: impl Into<PathBuf>) -> Self {
        Self::new(SandboxMode::ReadOnly, workspace_root)
    }

    /// 工作区可写策略。
    pub fn workspace_write(workspace_root: impl Into<PathBuf>) -> Self {
        Self::new(SandboxMode::WorkspaceWrite, workspace_root)
    }

    /// 不围栏策略。
    pub fn danger_full_access(workspace_root: impl Into<PathBuf>) -> Self {
        Self::new(SandboxMode::DangerFullAccess, workspace_root)
    }

    /// 追加一个额外可写根（构造期用，不做存在性校验）。
    pub fn with_additional_root(mut self, root: impl Into<PathBuf>) -> Self {
        self.additional_writable_roots.push(root.into());

        self
    }

    /// 本次调用的可写根集合。
    pub fn writable_roots(&self) -> Vec<PathBuf> {
        writable_roots(self)
    }
}

/// 可写根派生规则：**文件围栏与执行后端共用的唯一真源**。
///
/// - `read-only`：没有可写目录（执行后端另给固定接收器，如 `/dev/null`）；
/// - `workspace-write`：工作区根 + 显式额外根 + 平台临时区；
/// - `danger-full-access`：不围栏，不消费这份集合。
///
/// 只做词法拼接与去重，不做 canonicalize —— 路径身份由围栏侧负责解析，
/// 执行后端按同一份路径构造绑定规则。
pub fn writable_roots(policy: &SandboxPolicy) -> Vec<PathBuf> {
    match policy.mode {
        SandboxMode::ReadOnly | SandboxMode::DangerFullAccess => Vec::new(),
        SandboxMode::WorkspaceWrite => {
            let mut roots = Vec::with_capacity(2 + policy.additional_writable_roots.len());

            push_unique(&mut roots, policy.workspace_root.clone());
            for root in &policy.additional_writable_roots {
                push_unique(&mut roots, root.clone());
            }
            push_unique(&mut roots, std::env::temp_dir());

            roots
        }
    }
}

/// 按原顺序去重追加。
fn push_unique(roots: &mut Vec<PathBuf>, root: PathBuf) {
    if !roots.contains(&root) {
        roots.push(root);
    }
}

/// 后端实际管控的完整性。
///
/// 调用方据此决定"接受、提示还是拒绝"；后端不得把部分能力说成完整。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Enforcement {
    /// 后端管控了该模式承诺的全部文件效果。
    Full,
    /// 只管控子集（旧内核 ABI / Windows ACL 边界）。
    Partial,
}

impl Enforcement {
    /// 规范名称（日志与界面用）。
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Full => "Full",
            Self::Partial => "Partial",
        }
    }
}

impl fmt::Display for Enforcement {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(self.as_str())
    }
}
