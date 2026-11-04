//! 后端探测：一次，缓存到进程生命周期。
//!
//! 选择规则（`config.json` 的 `sandbox.exec.backend`）：
//!
//! - `auto`：按平台链走 —— Linux `bwrap` → `Landlock`；Windows 受限令牌；其它平台无候选；
//! - 指定后端：只试它，失败就**没有后端**（fail-closed），不会悄悄换成别的。
//!
//! 每个候选都要**真实执行**一次 read-only profile 包 `true`，退出 0 才算可用。

use harness_api::sandbox::Enforcement;

use super::bwrap;
#[cfg(target_os = "linux")]
use super::landlock;
use super::settings::ExecutionSettings;
#[cfg(windows)]
use super::windows;

/// 选中的后端。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Backend {
    /// Linux：bwrap（namespace 级隔离）。
    #[cfg_attr(
        not(target_os = "linux"),
        allow(dead_code, reason = "bwrap 只在 Linux 上被构造")
    )]
    Bwrap,
    /// Linux：Landlock（内核 LSM）。
    #[cfg_attr(
        not(target_os = "linux"),
        allow(dead_code, reason = "Landlock 只在 Linux 上被构造")
    )]
    Landlock,
    /// Windows：受限令牌 + Job Object（首版骨架，探测恒失败，所以 Linux 上不构造）。
    #[allow(dead_code, reason = "Windows 骨架保留：cfg(windows) 下才会被构造")]
    Windows,
    /// 没有可用后端：`exec` 必须 fail-closed。
    None,
}

impl Backend {
    /// 后端名（写进 `ExecOutcome.backend` 与能力报告）。
    pub const fn name(self) -> &'static str {
        match self {
            Self::Bwrap => bwrap::NAME,
            Self::Landlock => "landlock",
            Self::Windows => "windows-restricted",
            Self::None => "none",
        }
    }
}

/// 探测结论。
#[derive(Debug, Clone)]
pub struct Detection {
    /// 选中的后端。
    pub backend: Backend,
    /// 实际管控的完整性。
    pub enforcement: Enforcement,
    /// 备注：可用时是版本 + 探测结论，不可用时是失败原因。
    pub note: String,
}

/// 按配置选择并探测后端。
pub fn detect(settings: &ExecutionSettings) -> Detection {
    match settings.backend() {
        "bwrap" => bwrap_only(),
        "landlock" => landlock_only(),
        "windows-acl" => windows_only(),
        // 非法取值在宿主解析配置时就被拒了；这里兜底按 auto 处理
        _ => auto(),
    }
}

fn unavailable(reason: impl Into<String>) -> Detection {
    Detection {
        backend: Backend::None,
        enforcement: Enforcement::Partial,
        note: reason.into(),
    }
}

#[cfg(target_os = "linux")]
fn auto() -> Detection {
    let mut reasons = Vec::new();

    match bwrap::probe() {
        Ok(info) => {
            return Detection {
                backend: Backend::Bwrap,
                enforcement: info.enforcement,
                note: info.note,
            };
        }
        Err(error) => reasons.push(format!("bwrap：{error}")),
    }

    match landlock::probe() {
        Ok(info) => {
            return Detection {
                backend: Backend::Landlock,
                enforcement: info.enforcement,
                note: info.note,
            };
        }
        Err(error) => reasons.push(format!("Landlock：{error}")),
    }

    unavailable(format!("没有可用的安全代理（{}）", reasons.join("；")))
}

#[cfg(windows)]
fn auto() -> Detection {
    windows_only()
}

#[cfg(not(any(target_os = "linux", windows)))]
fn auto() -> Detection {
    unavailable("本平台首版没有可用的安全代理（Linux 先行，Windows 骨架，macOS 后置）")
}

#[cfg(target_os = "linux")]
fn bwrap_only() -> Detection {
    match bwrap::probe() {
        Ok(info) => Detection {
            backend: Backend::Bwrap,
            enforcement: info.enforcement,
            note: info.note,
        },
        Err(error) => unavailable(format!("bwrap 不可用：{error}")),
    }
}

#[cfg(not(target_os = "linux"))]
fn bwrap_only() -> Detection {
    unavailable("bwrap 后端只在 Linux 上提供")
}

#[cfg(target_os = "linux")]
fn landlock_only() -> Detection {
    match landlock::probe() {
        Ok(info) => Detection {
            backend: Backend::Landlock,
            enforcement: info.enforcement,
            note: info.note,
        },
        Err(error) => unavailable(format!("Landlock 不可用：{error}")),
    }
}

#[cfg(not(target_os = "linux"))]
fn landlock_only() -> Detection {
    unavailable("Landlock 后端只在 Linux 上提供")
}

#[cfg(windows)]
fn windows_only() -> Detection {
    match windows::probe() {
        Ok(info) => Detection {
            backend: Backend::Windows,
            enforcement: info.enforcement,
            note: info.note,
        },
        Err(error) => unavailable(error),
    }
}

#[cfg(not(windows))]
fn windows_only() -> Detection {
    unavailable("Windows 受限令牌后端只在 Windows 上提供")
}
