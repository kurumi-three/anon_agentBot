//! 宿主的文件中间层：`harness:fs` 的唯一实现。调用链固定为
//! **策略解析 → 围栏 → 本地 I/O → 审计**，纪律是"检查返回的那个路径就是实际操作的路径"。
//!
//! 变更目标按语义分两种定位（[`TargetKind`]）：
//! - **写入 / 建目录**：解析到真实目标（跟随末级符号链接，与 shell 的 `>` 一致）；
//! - **删除 / 改名源端**：只解析父目录、保留末级目录项（删除必须作用于链接本身）。
//!
//! 读取与观察（`stat` / `list`）不做围栏，只受部署侧 `readDeny` 约束：
//! 防越界写与误删，不防读泄漏（见 `docs/sandbox.md`）。

pub mod local;

use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;
use std::time::Instant;

use harness_api::sandbox::fs::{FileSystem, FsEntry, FsError, FsMetadata};
use harness_api::sandbox::{SandboxMode, SandboxPolicy};

use super::audit::{AuditEntry, AuditOutcome, AuditSink};
use super::containment;

/// 宿主内置的 `harness:fs` 实例（`main` 在注册前先 [`FsHub::configure`]）。
pub static DEFAULT_HUB: FsHub = FsHub::new();

/// 中间层的部署配置：默认策略、读拒绝名单、审计sink。
///
/// 由 `main` 从 [`crate::sandbox::PolicyResolver`] 构造一次；测试可以给每个 hub
/// 配自己的临时目录，不必改进程环境。
pub struct HubConfig {
    /// `policy == None` 时使用的回退策略（宿主内部/无会话调用）。
    pub default_policy: SandboxPolicy,
    /// 读拒绝名单（默认空 = 读全开）。
    pub read_deny: Vec<PathBuf>,
    /// 审计sink；`None` 表示不记。
    pub audit: Option<AuditSink>,
}

impl HubConfig {
    /// 只给默认策略。
    pub fn new(default_policy: SandboxPolicy) -> Self {
        Self {
            default_policy,
            read_deny: Vec::new(),
            audit: None,
        }
    }

    /// 设置读拒绝名单。
    pub fn with_read_deny(mut self, read_deny: Vec<PathBuf>) -> Self {
        self.read_deny = read_deny;

        self
    }

    /// 打开审计文件（父目录按需创建）。
    pub fn with_audit(mut self, path: &Path) -> io::Result<Self> {
        self.audit = Some(AuditSink::open(path)?);

        Ok(self)
    }
}

/// 变更目标的定位方式。
///
/// 区别只在**末级符号链接**：写入跟随它（与 shell 的 `>` 一致），
/// 删除/改名源端不跟随（要删的是链接本身）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum TargetKind {
    /// 解析到真实目标：写入与建目录用。
    Resolved,
    /// 只解析父目录、保留末级目录项：删除与改名源端用。
    Entry,
}

/// 文件中间层。
///
/// 除审计sink外无状态：策略逐调用携带，所以并发会话用不同策略互不影响。
pub struct FsHub {
    config: OnceLock<HubConfig>,
}

impl FsHub {
    /// 空实例：调用前需要 [`FsHub::configure`]（未配置时回退到 cwd 的 workspace-write）。
    pub const fn new() -> Self {
        Self {
            config: OnceLock::new(),
        }
    }

    /// 安装部署配置；只能成功一次。返回 `false` 表示已经配置过。
    pub fn configure(&self, config: HubConfig) -> bool {
        self.config.set(config).is_ok()
    }

    /// 部署配置；从未配置过时给一个安全的回退（cwd 为工作区的 workspace-write）。
    fn config(&self) -> &HubConfig {
        self.config.get_or_init(|| {
            let cwd = std::env::current_dir().unwrap_or_else(|_| std::env::temp_dir());

            HubConfig::new(SandboxPolicy::workspace_write(cwd))
        })
    }

    /// 部署默认策略：`policy == None` 时使用的回退。
    ///
    /// 工具层构造 `ToolContext` 时用它 —— 工具是进程级静态量，策略只能随调用传入。
    pub fn default_policy(&self) -> &SandboxPolicy {
        &self.config().default_policy
    }

    /// 本次调用的有效策略：显式传入优先，否则用部署默认。
    fn effective<'a>(&'a self, policy: Option<&'a SandboxPolicy>) -> &'a SandboxPolicy {
        policy.unwrap_or(&self.config().default_policy)
    }

    /// 变更前的统一检查：返回"检查过的、实际要操作的那个路径"。
    fn checked_target(
        &self,
        path: &Path,
        policy: &SandboxPolicy,
        kind: TargetKind,
    ) -> Result<PathBuf, FsError> {
        if policy.mode == SandboxMode::ReadOnly {
            return Err(FsError::denied(
                policy.mode,
                path,
                "只读模式：不允许文件变更",
            ));
        }

        let target = match kind {
            TargetKind::Resolved => {
                containment::resolve_target(path).map_err(|error| path_error(path, error))?
            }
            TargetKind::Entry => {
                containment::resolve_entry(path).map_err(|error| path_error(path, error))?
            }
        };

        if policy.mode == SandboxMode::DangerFullAccess {
            return Ok(target);
        }

        self.validate_additional_roots(path, policy)?;

        let roots = policy.writable_roots();

        match containment::is_writable(&target, &roots) {
            Ok(true) => Ok(target),
            Ok(false) => Err(FsError::denied(
                policy.mode,
                path,
                format!(
                    "目标不在任何可写根之下（可写根：{}）",
                    display_roots(&roots)
                ),
            )),
            Err(error) => Err(FsError::InvalidPath {
                path: path.to_path_buf(),
                reason: format!("可写根不可用：{error}"),
            }),
        }
    }

    /// 每次变更前复核额外可写根（配置期校验过，运行时也可能被删/被换成链接）。
    fn validate_additional_roots(
        &self,
        path: &Path,
        policy: &SandboxPolicy,
    ) -> Result<(), FsError> {
        for root in &policy.additional_writable_roots {
            let metadata = fs::symlink_metadata(root).map_err(|error| FsError::InvalidPath {
                path: path.to_path_buf(),
                reason: format!("额外可写根不可用（{}）：{error}", root.display()),
            })?;

            if metadata.file_type().is_symlink() || !metadata.is_dir() {
                return Err(FsError::InvalidPath {
                    path: path.to_path_buf(),
                    reason: format!("额外可写根必须是真实目录（{}）", root.display()),
                });
            }
        }

        Ok(())
    }

    /// 读拒绝名单检查（默认空，命中即拒绝）。
    ///
    /// 判定顺序：**词法命中优先，文件身份兜底**。
    ///
    /// - 名单条目可能指向**尚未创建**的路径（保护将来出现的文件），所以条目本身也
    ///   按 [`containment::resolve_target`] 的规则规范化（存在的部分 canonicalize，
    ///   缺失后缀原样拼回），再用词法比较；
    /// - 条目存在时再用文件身份兜底，识别符号链接 / 绑定挂载别名；
    /// - 条目**不可解析**（含不存在的 `..` 层级等配置错误）时报错，绝不当成"未命中"
    ///   放行 —— 名单写错时静默失效比拒绝读更危险。
    fn check_read_deny(&self, path: &Path, policy: &SandboxPolicy) -> Result<(), FsError> {
        let config = self.config();

        if config.read_deny.is_empty() {
            return Ok(());
        }

        let resolved =
            containment::resolve_target(path).map_err(|error| path_error(path, error))?;

        for deny in &config.read_deny {
            let deny = match containment::resolve_target(deny) {
                Ok(deny) => deny,
                Err(error) => {
                    return Err(FsError::InvalidPath {
                        path: path.to_path_buf(),
                        reason: format!("readDeny 条目不可解析（{}）：{error}", deny.display()),
                    });
                }
            };

            let lexical = resolved == deny || resolved.starts_with(&deny);

            if lexical || matches!(containment::is_under(&resolved, &deny), Ok(true)) {
                return Err(FsError::denied(
                    policy.mode,
                    path,
                    format!("读取被拒绝：命中 readDeny（{}）", deny.display()),
                ));
            }
        }

        Ok(())
    }

    /// 执行一次变更（写入/建目录语义：跟随末级链接），并审计成功/失败。
    fn mutate(
        &self,
        path: &Path,
        policy: Option<&SandboxPolicy>,
        op: &'static str,
        action: impl FnOnce(&Path) -> io::Result<()>,
    ) -> Result<(), FsError> {
        self.mutate_between(TargetKind::Resolved, path, None, policy, op, action)
    }

    /// 执行一次目录项变更（删除语义：不跟随末级链接），并审计成功/失败。
    fn mutate_entry(
        &self,
        path: &Path,
        policy: Option<&SandboxPolicy>,
        op: &'static str,
        action: impl FnOnce(&Path) -> io::Result<()>,
    ) -> Result<(), FsError> {
        self.mutate_between(TargetKind::Entry, path, None, policy, op, action)
    }

    /// 同 [`FsHub::mutate`]，但可选择定位方式，并让审计带上源路径（改名用）。
    fn mutate_between(
        &self,
        kind: TargetKind,
        path: &Path,
        from: Option<&Path>,
        policy: Option<&SandboxPolicy>,
        op: &'static str,
        action: impl FnOnce(&Path) -> io::Result<()>,
    ) -> Result<(), FsError> {
        let policy = self.effective(policy);
        let started = Instant::now();

        let checked = match self.checked_target(path, policy, kind) {
            Ok(checked) => checked,
            Err(error) => {
                self.record_error(policy, op, path, from, &error, started);

                return Err(error);
            }
        };

        let result = action(&checked).map_err(|error| io_error(&checked, error));

        match &result {
            Ok(()) => self.record_ok(policy, op, &checked, from, started),
            Err(error) => self.record_error(policy, op, &checked, from, error, started),
        }

        result
    }

    fn record_ok(
        &self,
        policy: &SandboxPolicy,
        op: &'static str,
        path: &Path,
        from: Option<&Path>,
        started: Instant,
    ) {
        self.record(policy, op, path, from, AuditOutcome::Ok, None, started);
    }

    fn record_error(
        &self,
        policy: &SandboxPolicy,
        op: &'static str,
        path: &Path,
        from: Option<&Path>,
        error: &FsError,
        started: Instant,
    ) {
        let outcome = match error {
            FsError::Denied { .. } => AuditOutcome::Denied,
            FsError::InvalidPath { .. } => AuditOutcome::Invalid,
            FsError::NotFound { .. } | FsError::Io { .. } => AuditOutcome::Failed,
        };

        self.record(
            policy,
            op,
            path,
            from,
            outcome,
            Some(error.to_string()),
            started,
        );
    }

    #[allow(clippy::too_many_arguments, reason = "审计字段本来就是一组平铺事实")]
    fn record(
        &self,
        policy: &SandboxPolicy,
        op: &'static str,
        path: &Path,
        from: Option<&Path>,
        outcome: AuditOutcome,
        reason: Option<String>,
        started: Instant,
    ) {
        let Some(sink) = &self.config().audit else {
            return;
        };

        sink.record(&AuditEntry {
            mode: policy.mode,
            op,
            path,
            from,
            outcome,
            reason: reason.as_deref(),
            duration: started.elapsed(),
        });
    }
}

impl Default for FsHub {
    fn default() -> Self {
        Self::new()
    }
}

impl FileSystem for FsHub {
    fn read_text(&self, path: &Path, policy: Option<&SandboxPolicy>) -> Result<String, FsError> {
        let policy = self.effective(policy);
        self.check_read_deny(path, policy)?;

        fs::read_to_string(path).map_err(|error| io_error(path, error))
    }

    fn read_bytes(&self, path: &Path, policy: Option<&SandboxPolicy>) -> Result<Vec<u8>, FsError> {
        let policy = self.effective(policy);
        self.check_read_deny(path, policy)?;

        fs::read(path).map_err(|error| io_error(path, error))
    }

    fn write_text(
        &self,
        path: &Path,
        content: &str,
        policy: Option<&SandboxPolicy>,
    ) -> Result<(), FsError> {
        self.mutate(path, policy, "write", |checked| {
            local::write_atomic(checked, content.as_bytes())
        })
    }

    fn write_bytes(
        &self,
        path: &Path,
        content: &[u8],
        policy: Option<&SandboxPolicy>,
    ) -> Result<(), FsError> {
        self.mutate(path, policy, "write", |checked| {
            local::write_atomic(checked, content)
        })
    }

    fn create_dir(&self, path: &Path, policy: Option<&SandboxPolicy>) -> Result<(), FsError> {
        self.mutate(path, policy, "createDir", |checked| {
            fs::create_dir_all(checked)
        })
    }

    fn remove_file(&self, path: &Path, policy: Option<&SandboxPolicy>) -> Result<(), FsError> {
        self.mutate_entry(path, policy, "remove", |checked| fs::remove_file(checked))
    }

    fn remove_dir(&self, path: &Path, policy: Option<&SandboxPolicy>) -> Result<(), FsError> {
        self.mutate_entry(path, policy, "removeDir", |checked| {
            // 指向目录的符号链接本身不是目录：Unix 的 rmdir 会返回 ENOTDIR，
            // 要删的是目录项，用 unlink
            if fs::symlink_metadata(checked)?.file_type().is_symlink() {
                return fs::remove_file(checked);
            }

            fs::remove_dir(checked)
        })
    }

    fn rename(
        &self,
        from: &Path,
        to: &Path,
        policy: Option<&SandboxPolicy>,
    ) -> Result<(), FsError> {
        let policy = self.effective(policy);
        let started = Instant::now();

        // 两端都校验：既不能从区外搬进来，也不能从区内搬出去。
        // 源端按"目录项"定位（搬走的是链接本身），目标端按真实目标定位（写入语义）。
        let checked_from = match self.checked_target(from, policy, TargetKind::Entry) {
            Ok(checked) => checked,
            Err(error) => {
                self.record_error(policy, "rename", from, Some(from), &error, started);

                return Err(error);
            }
        };

        let checked_to = match self.checked_target(to, policy, TargetKind::Resolved) {
            Ok(checked) => checked,
            Err(error) => {
                self.record_error(policy, "rename", to, Some(from), &error, started);

                return Err(error);
            }
        };

        let result =
            fs::rename(&checked_from, &checked_to).map_err(|error| io_error(&checked_to, error));

        match &result {
            Ok(()) => self.record_ok(policy, "rename", &checked_to, Some(&checked_from), started),
            Err(error) => self.record_error(
                policy,
                "rename",
                &checked_to,
                Some(&checked_from),
                error,
                started,
            ),
        }

        result
    }

    fn stat(&self, path: &Path) -> Result<FsMetadata, FsError> {
        // symlink_metadata：要看清楚"它本身是不是链接"，不能跟进去
        let metadata = fs::symlink_metadata(path).map_err(|error| io_error(path, error))?;

        Ok(FsMetadata {
            path: path.to_path_buf(),
            is_file: metadata.is_file(),
            is_dir: metadata.is_dir(),
            is_symlink: metadata.file_type().is_symlink(),
            len: metadata.len(),
            modified: metadata.modified().ok(),
        })
    }

    fn list(&self, path: &Path) -> Result<Vec<FsEntry>, FsError> {
        let directory = fs::read_dir(path).map_err(|error| io_error(path, error))?;

        let mut entries = Vec::new();
        for entry in directory {
            let entry = entry.map_err(|error| io_error(path, error))?;
            let name_os = entry.file_name();
            let metadata = entry.metadata().map_err(|error| io_error(path, error))?;

            entries.push(FsEntry {
                name: name_os.to_string_lossy().into_owned(),
                path: path.join(&name_os),
                is_dir: metadata.is_dir(),
                len: if metadata.is_dir() { 0 } else { metadata.len() },
            });
        }

        // 目录顺序由文件系统决定；排一下，调用方与测试才有稳定预期
        entries.sort_by(|left, right| left.name.cmp(&right.name));

        Ok(entries)
    }
}

/// I/O 错误 → 结构化错误。
fn io_error(path: &Path, error: io::Error) -> FsError {
    match error.kind() {
        io::ErrorKind::NotFound => FsError::NotFound {
            path: path.to_path_buf(),
        },
        io::ErrorKind::InvalidInput => FsError::InvalidPath {
            path: path.to_path_buf(),
            reason: error.to_string(),
        },
        _ => FsError::Io {
            path: path.to_path_buf(),
            reason: error.to_string(),
        },
    }
}

/// 路径解析错误 → 结构化错误（解析不出目标属于路径问题）。
fn path_error(path: &Path, error: io::Error) -> FsError {
    match error.kind() {
        io::ErrorKind::NotFound => FsError::NotFound {
            path: path.to_path_buf(),
        },
        _ => FsError::InvalidPath {
            path: path.to_path_buf(),
            reason: error.to_string(),
        },
    }
}

/// 拒绝信息里的可写根列表。
fn display_roots(roots: &[PathBuf]) -> String {
    if roots.is_empty() {
        return "（无）".to_string();
    }

    roots
        .iter()
        .map(|root| root.display().to_string())
        .collect::<Vec<_>>()
        .join("、")
}
