//! bwrap 后端（Linux）：namespace 级隔离，是首选。
//!
//! profile 固定为"先整体只读，再按可写根开洞"：
//!
//! ```text
//! bwrap --ro-bind / / --dev /dev --proc /proc --unshare-pid
//!       --die-with-parent --new-session
//!       [--bind <root> <root> ...]   # 仅 workspace-write
//!       -- <program> <args...>
//! ```
//!
//! 可写根来自 `harness_api::sandbox::writable_roots` —— 与 fs 围栏**同一真源**。
//! 刻意**不**追加 `--tmpfs /tmp`：临时区本身就在可写根集合里，用 `--bind`
//! 才能保证 fs 与 exec 看到同一份目录（设计文档 8.2 的"同源"要求）。

use std::ffi::OsString;
use std::path::Path;
use std::process::Command;
use std::time::Duration;

use harness_api::sandbox::{Enforcement, SandboxMode, SandboxPolicy, writable_roots};

use super::process::{self, ChildRegistry, LaunchSpec};

/// 后端名。
pub const NAME: &str = "bwrap";

/// 探测结果。
pub struct ProbeInfo {
    /// 该后端的完整性（bwrap 为 `Full`）。
    pub enforcement: Enforcement,
    /// 能力备注（版本 + 探测结论）。
    pub note: String,
}

/// 构造包装后的命令。
///
/// 注意 `launcher_environment()`：bwrap **自身**的环境与沙箱内命令的环境是两件事。
pub fn command(spec: &LaunchSpec, policy: &SandboxPolicy) -> Command {
    process::command_raw(
        "bwrap",
        args_for(spec, policy),
        &spec.cwd,
        &launcher_environment(),
    )
}

/// bwrap 进程自身的最小环境。
///
/// bwrap 是**隔离建立之前**运行的动态链接程序：调用方环境里的 `LD_PRELOAD` /
/// `LD_AUDIT` / `GLIBC_TUNABLES` 之类会在宿主权限下生效，等于把沙箱外的代码执行权
/// 交给调用方。所以调用方环境一律经 `--clearenv` + `--setenv` 交给沙箱内的命令，
/// launcher 自己只留"跑起来"所需的几个变量。
fn launcher_environment() -> Vec<(String, String)> {
    process::probe_environment()
}

/// 纯函数：拼 bwrap 的 argv（单测钉住 profile 形状）。
fn args_for(spec: &LaunchSpec, policy: &SandboxPolicy) -> Vec<OsString> {
    let mut args: Vec<OsString> = vec![
        "--ro-bind".into(),
        "/".into(),
        "/".into(),
        "--dev".into(),
        "/dev".into(),
        "--proc".into(),
        "/proc".into(),
        // 私有 PID：命令能管自己的后代，但看不到宿主进程
        "--unshare-pid".into(),
        // 宿主退出即回收，不留孤儿
        "--die-with-parent".into(),
        // 新会话：防 TIOCSTI
        "--new-session".into(),
    ];

    if policy.mode == SandboxMode::WorkspaceWrite {
        for root in writable_roots(policy) {
            args.push("--bind".into());
            args.push(root.clone().into_os_string());
            args.push(root.into_os_string());
        }
    }

    // 环境：先清空 bwrap 自己继承到的，再按调用方给的全量设置 ——
    // 沙箱内的命令看到的就是 `ExecRequest.env`，不多不少
    args.push("--clearenv".into());

    for (key, value) in &spec.env {
        if key.is_empty() {
            continue;
        }

        args.push("--setenv".into());
        args.push(key.clone().into());
        args.push(value.clone().into());
    }

    args.push("--".into());
    args.push(spec.program.clone().into_os_string());
    args.extend(spec.args.iter().map(OsString::from));

    args
}

/// 探测：先看版本，再**真实执行**一次 read-only profile 包 `true`。
///
/// 只有真实执行过才算可用 —— 二进制存在但 user namespace 被禁用的机器上，
/// `--unshare-pid` 会在运行时失败，光看 `--version` 发现不了。
pub fn probe() -> Result<ProbeInfo, String> {
    let version = version()?;

    let cwd = std::env::current_dir().map_err(|error| format!("取当前目录失败：{error}"))?;
    let env = process::probe_environment();
    let spec = LaunchSpec {
        program: process::resolve_program(Path::new("true"), &env, &cwd),
        args: Vec::new(),
        cwd: cwd.clone(),
        env,
    };
    let policy = SandboxPolicy::read_only(&cwd);
    let command = command(&spec, &policy);
    let registry = ChildRegistry::default();

    let outcome = process::run(
        command,
        Vec::new(),
        Duration::from_secs(10),
        64 * 1024,
        &registry,
    )
    .map_err(|error| format!("bwrap 探测执行失败：{error}"))?;

    if outcome.timed_out {
        return Err("bwrap 探测超时".to_string());
    }

    if !outcome.status.success() {
        return Err(format!(
            "bwrap 探测命令失败（{:?}）：{}",
            outcome.status,
            String::from_utf8_lossy(&outcome.stderr.bytes).trim()
        ));
    }

    Ok(ProbeInfo {
        enforcement: Enforcement::Full,
        note: format!("{version}；read-only 探测通过"),
    })
}

fn version() -> Result<String, String> {
    let output = Command::new("bwrap")
        .arg("--version")
        .output()
        .map_err(|error| format!("bwrap 不可执行：{error}"))?;

    if !output.status.success() {
        return Err(format!("bwrap --version 失败（{:?}）", output.status));
    }

    let version = String::from_utf8_lossy(&output.stdout).trim().to_string();

    if version.is_empty() {
        return Err("bwrap --version 没有输出".to_string());
    }

    Ok(version)
}
