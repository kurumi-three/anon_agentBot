//! Landlock 后端（Linux 5.13+）：没有 bwrap 时的兜底，不需要 root。
//!
//! 分工是刻意的：
//!
//! - **父进程**构造 ruleset：`landlock_create_ruleset` + 逐条 `landlock_add_rule`
//!   （读按"读全开"授权 `/`，写按 `writable_roots`，`/dev` 给固定接收器）；
//! - **子进程 `pre_exec` 只做两个系统调用**：`prctl(PR_SET_NO_NEW_PRIVS, 1)` +
//!   `landlock_restrict_self(ruleset, 0)`。fork 之后不分配、不加锁、不格式化字符串 ——
//!   这是多线程进程里 `pre_exec` 的硬约束。
//!
//! 旧内核缺少的权限类别**如实降级**到 [`Enforcement::Partial`]：
//! ABI < 3 无法限制 `TRUNCATE`，ABI < 2 无法限制跨目录 `REFER`。

use std::fs::File;
use std::io;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};
use std::os::unix::process::CommandExt;
use std::path::Path;
use std::process::Command;
use std::time::Duration;

use harness_api::sandbox::{Enforcement, SandboxMode, SandboxPolicy, writable_roots};

use super::process::{self, ChildRegistry, LaunchSpec};

/// 后端名。
pub const NAME: &str = "landlock";

// fs 访问权限（与 include/uapi/linux/landlock.h 一致）
const ACCESS_FS_EXECUTE: u64 = 1 << 0;
const ACCESS_FS_WRITE_FILE: u64 = 1 << 1;
const ACCESS_FS_READ_FILE: u64 = 1 << 2;
const ACCESS_FS_READ_DIR: u64 = 1 << 3;
const ACCESS_FS_REMOVE_DIR: u64 = 1 << 4;
const ACCESS_FS_REMOVE_FILE: u64 = 1 << 5;
const ACCESS_FS_MAKE_CHAR: u64 = 1 << 6;
const ACCESS_FS_MAKE_DIR: u64 = 1 << 7;
const ACCESS_FS_MAKE_REG: u64 = 1 << 8;
const ACCESS_FS_MAKE_SOCK: u64 = 1 << 9;
const ACCESS_FS_MAKE_FIFO: u64 = 1 << 10;
const ACCESS_FS_MAKE_BLOCK: u64 = 1 << 11;
const ACCESS_FS_MAKE_SYM: u64 = 1 << 12;
/// ABI 2 起支持。
const ACCESS_FS_REFER: u64 = 1 << 13;
/// ABI 3 起支持。
const ACCESS_FS_TRUNCATE: u64 = 1 << 14;
/// ABI 5 起支持。
const ACCESS_FS_IOCTL_DEV: u64 = 1 << 15;

/// `landlock_create_ruleset` 的查询版本标志。
const CREATE_RULESET_VERSION: u32 = 1;
/// 规则类型：路径下的对象。
const RULE_PATH_BENEATH: u32 = 1;

#[repr(C)]
struct RulesetAttr {
    handled_access_fs: u64,
}

/// 内核 UAPI 里是 `__attribute__((packed))`，必须是 12 字节。
#[repr(C, packed)]
struct PathBeneathAttr {
    allowed_access: u64,
    parent_fd: i32,
}

/// 探测结果。
pub struct ProbeInfo {
    /// `Full`（ABI ≥ 3）或 `Partial`（旧内核）。
    pub enforcement: Enforcement,
    /// 能力备注。
    pub note: String,
}

/// 已构造好、等待子进程 `restrict_self` 的 ruleset。
///
/// **必须在 `spawn` 之后才能 drop**：`pre_exec` 里还要用到它的 fd。
pub struct Ruleset {
    fd: OwnedFd,
}

impl Ruleset {
    fn create(policy: &SandboxPolicy, abi: u32) -> Result<Self, String> {
        let handled = supported_rights(abi);
        let attr = RulesetAttr {
            handled_access_fs: handled,
        };

        let result = unsafe {
            libc::syscall(
                libc::SYS_landlock_create_ruleset,
                &attr as *const RulesetAttr,
                std::mem::size_of::<RulesetAttr>(),
                0u32,
            )
        };

        if result < 0 {
            return Err(format!(
                "landlock_create_ruleset 失败：{}",
                io::Error::last_os_error()
            ));
        }

        // SAFETY: 内核刚返回一个我们独占的 fd；OwnedFd 负责关闭。
        let fd = unsafe { OwnedFd::from_raw_fd(result as RawFd) };
        let ruleset = Self { fd };

        // 读全开：读不围栏（与 fs 中间层的威胁模型一致）
        ruleset.add_path(Path::new("/"), read_rights())?;

        // 固定接收器：/dev/null 之类的写不能挡
        let mut device_rights = ACCESS_FS_WRITE_FILE;
        if abi >= 5 {
            device_rights |= ACCESS_FS_IOCTL_DEV;
        }
        ruleset.add_path(Path::new("/dev"), device_rights)?;

        if policy.mode == SandboxMode::WorkspaceWrite {
            for root in writable_roots(policy) {
                ruleset.add_path(&root, write_rights(abi))?;
            }
        }

        Ok(ruleset)
    }

    /// 给一个路径挂规则：`allowed_access` 只对该路径之下的对象生效。
    fn add_path(&self, path: &Path, allowed_access: u64) -> Result<(), String> {
        let file = File::open(path)
            .map_err(|error| format!("Landlock 规则根不可用（{}）：{error}", path.display()))?;

        let attr = PathBeneathAttr {
            allowed_access,
            parent_fd: file.as_raw_fd(),
        };

        // 注意：第 4 个参数是 flags（u32），不是结构体大小 ——
        // 规则结构体的大小由 rule_type 隐含。传成 size 会得到 EINVAL。
        let result = unsafe {
            libc::syscall(
                libc::SYS_landlock_add_rule,
                self.fd.as_raw_fd(),
                RULE_PATH_BENEATH,
                &attr as *const PathBeneathAttr,
                0u32,
            )
        };

        if result != 0 {
            return Err(format!(
                "landlock_add_rule 失败（{}）：{}",
                path.display(),
                io::Error::last_os_error()
            ));
        }

        Ok(())
    }
}

/// 查询内核支持的 Landlock ABI 版本。
pub fn abi_version() -> Result<u32, String> {
    let result = unsafe {
        libc::syscall(
            libc::SYS_landlock_create_ruleset,
            std::ptr::null::<RulesetAttr>(),
            0usize,
            CREATE_RULESET_VERSION,
        )
    };

    if result < 0 {
        return Err(format!(
            "内核不支持 Landlock（或未启用）：{}",
            io::Error::last_os_error()
        ));
    }

    Ok(result as u32)
}

/// 给命令装上 Landlock：ruleset 在父进程构造，`pre_exec` 只做两个系统调用。
///
/// 返回值里的 [`Ruleset`] 必须活到 `spawn` 之后（调用方用 `_ruleset` 绑定住）。
pub fn prepare(mut command: Command, policy: &SandboxPolicy) -> Result<(Command, Ruleset), String> {
    let abi = abi_version()?;
    let ruleset = Ruleset::create(policy, abi)?;
    let fd = ruleset.fd.as_raw_fd();

    // SAFETY: 闭包只捕获一个 fd（Copy），不分配、不加锁、不格式化字符串。
    unsafe {
        command.pre_exec(move || {
            if libc::prctl(libc::PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0 {
                return Err(io::Error::last_os_error());
            }

            if libc::syscall(libc::SYS_landlock_restrict_self, fd, 0u32) != 0 {
                return Err(io::Error::last_os_error());
            }

            Ok(())
        });
    }

    Ok((command, ruleset))
}

/// 探测：ABI 可用，并且真的能以 read-only 规则执行一次 `true`。
pub fn probe() -> Result<ProbeInfo, String> {
    let abi = abi_version()?;

    let cwd = std::env::current_dir().map_err(|error| format!("取当前目录失败：{error}"))?;
    let env = process::probe_environment();
    let spec = LaunchSpec {
        program: process::resolve_program(Path::new("true"), &env, &cwd),
        args: Vec::new(),
        cwd: cwd.clone(),
        env,
    };
    let policy = SandboxPolicy::read_only(&cwd);

    let command = process::command(&spec);
    let (command, _ruleset) = prepare(command, &policy)?;

    let registry = ChildRegistry::default();
    let outcome = process::run(
        command,
        Vec::new(),
        Duration::from_secs(10),
        64 * 1024,
        &registry,
    )
    .map_err(|error| format!("Landlock 探测执行失败：{error}"))?;

    if outcome.timed_out {
        return Err("Landlock 探测超时".to_string());
    }

    if !outcome.status.success() {
        return Err(format!(
            "Landlock 探测命令失败（{:?}）：{}",
            outcome.status,
            String::from_utf8_lossy(&outcome.stderr.bytes).trim()
        ));
    }

    Ok(ProbeInfo {
        enforcement: enforcement_for(abi),
        note: format!("Landlock ABI {abi}；read-only 探测通过"),
    })
}

/// ABI 3 起 `TRUNCATE` 也被管控，才算完整；更旧的 ABI 如实标 `Partial`。
fn enforcement_for(abi: u32) -> Enforcement {
    if abi >= 3 {
        Enforcement::Full
    } else {
        Enforcement::Partial
    }
}

/// 读权限：执行 + 读文件 + 读目录。
fn read_rights() -> u64 {
    ACCESS_FS_EXECUTE | ACCESS_FS_READ_FILE | ACCESS_FS_READ_DIR
}

/// 写权限：变更 / 建删 / 改名，按 ABI 逐级补齐。
fn write_rights(abi: u32) -> u64 {
    let mut rights = ACCESS_FS_WRITE_FILE
        | ACCESS_FS_REMOVE_DIR
        | ACCESS_FS_REMOVE_FILE
        | ACCESS_FS_MAKE_CHAR
        | ACCESS_FS_MAKE_DIR
        | ACCESS_FS_MAKE_REG
        | ACCESS_FS_MAKE_SOCK
        | ACCESS_FS_MAKE_FIFO
        | ACCESS_FS_MAKE_BLOCK
        | ACCESS_FS_MAKE_SYM;

    if abi >= 2 {
        rights |= ACCESS_FS_REFER;
    }

    if abi >= 3 {
        rights |= ACCESS_FS_TRUNCATE;
    }

    if abi >= 5 {
        rights |= ACCESS_FS_IOCTL_DEV;
    }

    rights
}

/// 内核支持的全部权限（handled 集合）。
fn supported_rights(abi: u32) -> u64 {
    read_rights() | write_rights(abi)
}
