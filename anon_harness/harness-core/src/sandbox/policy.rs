//! 策略解析：把 `config.json` 的 `sandbox` 段变成逐调用携带的 [`SandboxPolicy`]。
//!
//! 三件事：
//!
//! 1. **一次解析**：`~` / 相对路径在这里落到绝对路径，额外可写根在这里校验
//!    （必须存在、必须是目录、不能是符号链接）；
//! 2. **按会话派生**：`for_session(cwd)` 把会话不可变 cwd 当作 `workspace_root`，
//!    与调用方传入的同一份策略一起交给 fs 与 exec。
//!
//! 解析失败**不静默降级**：配置写错时宿主启动就报错，不带病跑。

use std::error::Error;
use std::ffi::OsStr;
use std::fmt;
use std::fs;
use std::path::{Component, Path, PathBuf};

use harness_api::config::FileManager;
use harness_api::sandbox::{SandboxMode, SandboxPolicy};

use crate::config::files::WORKSPACE;
use crate::config::sandbox::Sandbox;

/// 策略解析失败。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PolicyError(String);

impl PolicyError {
    fn new(message: impl Into<String>) -> Self {
        Self(message.into())
    }

    /// 多条问题合成一个错误（一次报全）；多行用 `  - ` 引出，便于直接打印。
    fn many(problems: Vec<String>) -> Self {
        Self(problems.join("\n  - "))
    }
}

impl fmt::Display for PolicyError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(&self.0)
    }
}

impl Error for PolicyError {}

/// 策略解析器：宿主里**唯一**的来源。
///
/// fs 中间层与 exec 插件都从它派生出的同一份 [`SandboxPolicy`] 取可写根，
/// 所以两边不会约束到不同的目录。
#[derive(Debug, Clone)]
pub struct PolicyResolver {
    mode: SandboxMode,
    workspace_root: PathBuf,
    additional_writable_roots: Vec<PathBuf>,
    read_deny: Vec<PathBuf>,
    audit: bool,
}

impl PolicyResolver {
    /// 从配置的 `sandbox` 段构造；`root` 是数据目录（`~/.harness` 或 `HARNESS_HOME`）。
    ///
    /// `workspace-write` 下会**创建默认工作区**（首次运行即可用）；额外可写根与读拒绝名单
    /// 在这里落地检查，**所有坏条目一次报全**（不是只报第一个）。
    /// `exec.backend` 的取值属于形状，由 `config` 层在读到配置时就拦住了。
    pub fn from_config(section: &Sandbox, files: &FileManager) -> Result<Self, PolicyError> {
        let mode = SandboxMode::from(section.mode);
        let mut problems = Vec::new();

        let workspace_root = resolve_workspace(section, files)
            .map_err(|error| problems.push(error.to_string()))
            .ok();

        let mut additional_writable_roots =
            Vec::with_capacity(section.additional_writable_roots.len());

        for path in &section.additional_writable_roots {
            match resolve_writable_root(path, files.root()) {
                Ok(path) => additional_writable_roots.push(path),
                Err(error) => problems.push(error.to_string()),
            }
        }

        let mut read_deny = Vec::with_capacity(section.read_deny.len());

        for path in &section.read_deny {
            match resolve_read_deny(path, files.root()) {
                Ok(path) => read_deny.push(path),
                Err(error) => problems.push(error.to_string()),
            }
        }

        // 工作区解析失败时 problems 一定非空，所以先报这一批，不去拼半个解析器
        if !problems.is_empty() {
            return Err(PolicyError::many(problems));
        }

        let workspace_root = workspace_root.expect("问题表为空就等于工作区已解析成功");

        Ok(Self {
            mode,
            workspace_root,
            additional_writable_roots,
            read_deny,
            audit: section.audit,
        })
    }

    /// 部署默认模式。
    pub fn mode(&self) -> SandboxMode {
        self.mode
    }

    /// 配置里的默认工作区（已解析成绝对路径）。
    pub fn workspace_root(&self) -> &Path {
        &self.workspace_root
    }

    /// 读拒绝名单（默认空）。
    pub fn read_deny(&self) -> &[PathBuf] {
        &self.read_deny
    }

    /// 是否写审计日志。
    pub fn audit_enabled(&self) -> bool {
        self.audit
    }

    /// 会话策略：`cwd` 就是写入边界。
    pub fn for_session(&self, cwd: &Path) -> SandboxPolicy {
        let workspace_root = cwd.canonicalize().unwrap_or_else(|_| cwd.to_path_buf());

        SandboxPolicy {
            mode: self.mode,
            workspace_root,
            additional_writable_roots: self.additional_writable_roots.clone(),
        }
    }

    /// 宿主无会话调用的回退策略（工作区取配置里的默认工作区）。
    pub fn default_policy(&self) -> SandboxPolicy {
        self.for_session(&self.workspace_root)
    }
}

/// 工作区：解析 → `workspace-write` 下创建 → 已存在就解析成真实路径。
fn resolve_workspace(section: &Sandbox, files: &FileManager) -> Result<PathBuf, PolicyError> {
    let mut workspace_root = match &section.workspace {
        Some(path) => resolve_config_path(path, files.root())?,
        None => files
            .path(&WORKSPACE)
            .map_err(|error| PolicyError::new(error.to_string()))?,
    };

    if SandboxMode::from(section.mode) == SandboxMode::WorkspaceWrite {
        fs::create_dir_all(&workspace_root).map_err(|error| {
            PolicyError::new(format!(
                "工作区不可用（{}）：{error}",
                workspace_root.display()
            ))
        })?;
    }

    // 已存在就解析成真实路径，便于日志与围栏比较（不存在时保留原样，不强制创建）
    if workspace_root.exists() {
        workspace_root = workspace_root.canonicalize().map_err(|error| {
            PolicyError::new(format!(
                "工作区无法解析（{}）：{error}",
                workspace_root.display()
            ))
        })?;
    }

    Ok(workspace_root)
}

/// 额外可写根：配置路径 → 存在性与身份的落地校验。
fn resolve_writable_root(path: &Path, root: &Path) -> Result<PathBuf, PolicyError> {
    validate_writable_root(&resolve_config_path(path, root)?)
}

/// 读拒绝名单条目：配置路径 → 与围栏侧相同的规范化。
///
/// 条目可以指向**尚未创建**的路径（保护将来出现的文件），所以不要求存在性；
/// 解析不出来（例如缺失层级里出现 `..`）就是配置错误 —— 读拒绝名单不该在运行期静默失效。
fn resolve_read_deny(path: &Path, root: &Path) -> Result<PathBuf, PolicyError> {
    let path = resolve_config_path(path, root)?;

    super::containment::resolve_target(&path).map_err(|error| {
        PolicyError::new(format!(
            "readDeny 条目不可解析（{}）：{error}",
            path.display()
        ))
    })
}

/// 额外可写根校验：必须存在、必须是目录、不能是符号链接。
fn validate_writable_root(path: &Path) -> Result<PathBuf, PolicyError> {
    let metadata = fs::symlink_metadata(path).map_err(|error| {
        PolicyError::new(format!("额外可写根不可用（{}）：{error}", path.display()))
    })?;

    if metadata.file_type().is_symlink() {
        return Err(PolicyError::new(format!(
            "额外可写根不能是符号链接（{}）",
            path.display()
        )));
    }

    if !metadata.is_dir() {
        return Err(PolicyError::new(format!(
            "额外可写根必须是目录（{}）",
            path.display()
        )));
    }

    path.canonicalize().map_err(|error| {
        PolicyError::new(format!("额外可写根无法解析（{}）：{error}", path.display()))
    })
}

/// 配置路径落盘规则：`~` 展开 → 相对路径相对数据目录。
fn resolve_config_path(path: &Path, root: &Path) -> Result<PathBuf, PolicyError> {
    let expanded = expand_tilde(path, crate::config::files::home_dir().as_deref())?;

    Ok(if expanded.is_absolute() {
        expanded
    } else {
        root.join(expanded)
    })
}

/// `~` 展开为家目录；没有家目录时**报错**，不猜。
fn expand_tilde(path: &Path, home: Option<&Path>) -> Result<PathBuf, PolicyError> {
    let mut components = path.components();

    match components.next() {
        Some(Component::Normal(first)) if first == OsStr::new("~") => {
            let home = home.ok_or_else(|| {
                PolicyError::new("无法展开 ~：找不到家目录（HOME / USERPROFILE）")
            })?;

            Ok(home.join(components.as_path()))
        }
        _ => Ok(path.to_path_buf()),
    }
}
