//! 程序执行契约：请求、结果、错误与 [`SandboxRunner`]。
//!
//! 默认实现由宿主内置（`harness-core/src/sandbox/exec/`）：主流平台开箱即用；
//! 插件可以注册同名服务接替，用于非主流 OS / 容器 / 远程执行器。
//!
//! 实现方自己 spawn 子进程：Landlock 需要 `pre_exec` 装 ruleset，只返回 argv 表达不了。

use std::fmt;
use std::path::PathBuf;
use std::time::Duration;

use crate::NamespacedKey;
use crate::service::ServiceInterface;

use super::{Enforcement, SandboxPolicy};

/// 一次程序执行请求。环境变量由调用方全量给出，不由插件继承宿主环境。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ExecRequest {
    /// 要执行的程序。允许是相对名（按 `env` 里的 `PATH` 解析）。
    pub program: PathBuf,
    /// 命令行参数（不含 argv[0]）。
    pub args: Vec<String>,
    /// 子进程工作目录。
    pub cwd: PathBuf,
    /// 全量环境变量。
    pub env: Vec<(String, String)>,
    /// 标准输入内容（一次性写入后关闭）。
    pub stdin: Vec<u8>,
    /// 超时；执行器可按部署上限收紧，不能放宽。
    pub timeout: Duration,
    /// stdout / stderr 各自的上限（字节）。
    pub output_limit: usize,
    /// 审计与日志用标签（如 `"tool:bash"`）。
    pub label: Option<String>,
}

/// 一次执行的结果。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ExecOutcome {
    /// 终止方式。
    pub status: ExecStatus,
    /// 标准输出（已按上限截断）。
    pub stdout: Vec<u8>,
    /// 标准错误（已按上限截断）。
    pub stderr: Vec<u8>,
    /// 是否发生过截断。
    pub truncated: bool,
    /// 实际耗时。
    pub duration: Duration,
    /// 后端名由实现方定义（`"bwrap"` / `"landlock"` / `"windows-restricted"` / `"none"`）。
    pub backend: String,
    /// 该后端实际管控的完整性。
    pub enforcement: Enforcement,
}

/// 子进程的终止方式。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ExecStatus {
    /// 正常退出，携带退出码。
    Exited(i32),
    /// 被信号终止（Unix 信号号；Windows 上暂不使用）。
    Signaled(i32),
    /// 超时，已回收进程组。
    TimedOut,
    /// 没有可用的安全代理：命令**从未执行**（fail-closed）。
    Unavailable {
        /// 为什么没有可用后端。
        reason: String,
    },
}

impl fmt::Display for ExecStatus {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Exited(code) => write!(formatter, "退出码 {code}"),
            Self::Signaled(signal) => write!(formatter, "被信号 {signal} 终止"),
            Self::TimedOut => formatter.write_str("超时"),
            Self::Unavailable { reason } => write!(formatter, "未执行：{reason}"),
        }
    }
}

/// 执行器返回的错误。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum SandboxError {
    /// 执行器未注册 / 宿主未就绪 / 没有可用后端。
    Unavailable {
        /// 具体原因。
        reason: String,
    },
    /// 后端明确拒绝执行（例如策略要求的能力后端不支持）。
    Refused {
        /// 后端名。
        backend: String,
        /// 拒绝原因。
        reason: String,
    },
    /// 已尝试执行但失败（spawn / 管道 / 回收）。
    Failed {
        /// 具体原因。
        reason: String,
    },
}

impl fmt::Display for SandboxError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Unavailable { reason } => write!(formatter, "沙箱不可用：{reason}"),
            Self::Refused { backend, reason } => {
                write!(formatter, "{backend} 拒绝执行：{reason}")
            }
            Self::Failed { reason } => write!(formatter, "执行失败：{reason}"),
        }
    }
}

impl std::error::Error for SandboxError {}

/// 执行器自报的能力：后端名、完整性、备注（版本探测结果）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RunnerCapability {
    /// 后端名（`"bwrap"` / `"landlock"` / `"windows-restricted"` / `"none"`）。
    pub backend: String,
    /// 实际管控的完整性。
    pub enforcement: Enforcement,
    /// 例如 `"bwrap 0.9；Landlock ABI 5"`。
    pub note: String,
}

/// 程序执行的唯一出入口。
///
/// 默认实现由宿主内置（`harness-core/src/sandbox/exec/`）：主流平台开箱即用；
/// 插件可以注册同名服务接替，用于非主流 OS / 容器 / 远程执行器。
///
/// 实现方自己 spawn 子进程，而不是只返回包装后的 argv：Landlock 需要 `pre_exec`
/// 装 ruleset，无法用 argv 表达。实现必须 fail-closed —— 没有可用安全代理时返回
/// `Unavailable`，绝不明文透传原始命令。
pub trait SandboxRunner: Send + Sync {
    /// 在策略约束下执行一次。
    fn exec(
        &self,
        request: &ExecRequest,
        policy: &SandboxPolicy,
    ) -> Result<ExecOutcome, SandboxError>;

    /// 当前后端能力（探测结果在插件生命周期内缓存）。
    fn capability(&self) -> RunnerCapability;
}

impl ServiceInterface for dyn SandboxRunner + 'static {
    const NAME: NamespacedKey = NamespacedKey::new("harness", "exec");
}
