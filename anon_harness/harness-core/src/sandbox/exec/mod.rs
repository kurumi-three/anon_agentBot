//! 程序执行能力（宿主内置默认件，服务身份 `harness:exec`）。
//!
//! 后端链：Linux `bwrap → landlock`；Windows 受限令牌（首版 fail-closed 骨架）；其它平台无候选。
//! 内置而非插件的理由：主流平台必须开箱即用，否则"没有隔离"会成为可接受的默认状态。
//! 插件注册同名身份即可接替（非主流 OS / 容器 / 远程执行器）。

#[cfg_attr(
    not(target_os = "linux"),
    allow(dead_code, reason = "bwrap 后端只在 Linux 上被探测与选中")
)]
mod bwrap;
#[cfg(target_os = "linux")]
mod landlock;
mod probe;
mod process;
mod runner;
mod settings;
#[cfg(windows)]
mod windows;

pub use settings::ExecutionSettings;

use std::sync::OnceLock;

use harness_api::sandbox::exec::SandboxRunner;

use self::runner::Runner;

/// 宿主内置执行器：初始化时探测一次后端，之后沿用。
static RUNNER: OnceLock<Runner> = OnceLock::new();

/// 安装默认执行器（读配置 + 探测后端）。返回 `false` 表示已经初始化过。
///
/// 探测失败不算初始化失败：没有可用后端时 `exec` 走 fail-closed，宿主照常启动。
pub fn init(settings: ExecutionSettings) -> bool {
    RUNNER.set(Runner::detect(settings)).is_ok()
}

/// 已安装的执行器（服务注册与能力查询用）。
pub fn get() -> Option<&'static dyn SandboxRunner> {
    RUNNER.get().map(|runner| runner as &dyn SandboxRunner)
}

/// 进程退出前回收仍在运行的子进程。
pub fn shutdown() {
    if let Some(runner) = RUNNER.get() {
        runner.shutdown();
    }
}
