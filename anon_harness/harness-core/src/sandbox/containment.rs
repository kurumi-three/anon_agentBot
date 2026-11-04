//! containment：判断目标路径是否落在某个可写根之下。
//!
//! 两步，顺序固定：
//!
//! 1. **解析目标**（[`resolve_target`]）：最深存在祖先 `canonicalize`，缺失后缀原样拼回。
//!    这样"文件还不存在"与"路径里有符号链接"能同时处理；
//! 2. **包含判定**（[`is_under`]）：先做词法快速路径，词法不等时沿祖先链比对文件身份
//!    （Unix：`dev + ino`），识别符号链接 / 绑定挂载别名。
//!
//! 这是**可信代码里的策略检查**，不是内核边界：它防"模型给的路径"，
//! 不防"对抗性宿主进程"。检查与系统调用之间的残留 TOCTOU 是设计接受的风险
//! （见 `docs/sandbox.md` 第 11 节）。

use std::fs;
use std::io;
use std::path::{Component, Path, PathBuf};

/// 把目标解析成"真实路径"：已存在的部分走 `canonicalize`，不存在的后缀原样拼回。
///
/// # 错误
///
/// - 空路径；
/// - 缺失后缀里出现 `..`（无法安全解析，宁可拒绝也不猜）；
/// - 其它 I/O 错误（例如祖先目录无权限）。
pub fn resolve_target(path: &Path) -> io::Result<PathBuf> {
    if path.as_os_str().is_empty() {
        return Err(invalid("路径为空"));
    }

    let absolute = if path.is_absolute() {
        path.to_path_buf()
    } else {
        std::env::current_dir()?.join(path)
    };

    // 从目标本身开始逐级向上，找到第一个能 canonicalize 的祖先
    let mut candidate = absolute.as_path();
    loop {
        match candidate.canonicalize() {
            Ok(resolved) => {
                let suffix = absolute
                    .strip_prefix(candidate)
                    .map_err(|_| invalid("路径解析失败：祖先不是前缀"))?;

                let mut resolved = resolved;
                for component in suffix.components() {
                    match component {
                        Component::Normal(part) => resolved.push(part),
                        Component::CurDir => {}
                        // 不存在的层级里出现 `..`：它的真实含义取决于将来出现的东西，
                        // 不能按词法猜。拒绝，让调用方改用已存在的路径。
                        Component::ParentDir => {
                            return Err(invalid("路径包含不存在的 .. 层级，无法安全解析"));
                        }
                        Component::RootDir | Component::Prefix(_) => {
                            return Err(invalid("路径解析失败：后缀里出现根组件"));
                        }
                    }
                }

                return Ok(resolved);
            }
            Err(error) if error.kind() == io::ErrorKind::NotFound => {}
            Err(error) => return Err(error),
        }

        match candidate.parent() {
            Some(parent) => candidate = parent,
            None => {
                return Err(io::Error::new(
                    io::ErrorKind::NotFound,
                    "没有可用的祖先目录",
                ));
            }
        }
    }
}

/// 解析**目录项**路径：只 `canonicalize` 父目录，末级名字原样拼回。
///
/// 删除与改名源端要用它，不能用 [`resolve_target`]：后者会跟随末级符号链接，
/// 那样 `remove_file(工作区/link)` 删掉的是链接指向的文件，而链接本身留下来
/// （指向区外时则永远删不掉链接）。删除必须作用于"目录项"。
///
/// # 错误
///
/// - 空路径，或末级没有文件名（`/`、`..`、`.`）；
/// - 父目录不存在 / 无权限（删除与改名不凭词法猜，宁可拒绝）。
pub fn resolve_entry(path: &Path) -> io::Result<PathBuf> {
    if path.as_os_str().is_empty() {
        return Err(invalid("路径为空"));
    }

    let absolute = if path.is_absolute() {
        path.to_path_buf()
    } else {
        std::env::current_dir()?.join(path)
    };

    let Some(name) = absolute.file_name() else {
        return Err(invalid("路径没有末级目录项，不能作为删除/改名目标"));
    };

    let Some(parent) = absolute.parent() else {
        return Err(invalid("路径没有父目录"));
    };

    let parent = parent.canonicalize().map_err(|error| {
        io::Error::new(
            error.kind(),
            format!("父目录无法解析（{}）：{error}", parent.display()),
        )
    })?;

    Ok(parent.join(name))
}

/// 目标（应已由 [`resolve_target`] 解析）是否等于 `root` 或位于其下。
///
/// `root` 会先 `canonicalize`；目标不存在也可以判定（用祖先身份兜底）。
pub fn is_under(target: &Path, root: &Path) -> io::Result<bool> {
    let root = root.canonicalize()?;

    if is_lexically_under(target, &root) {
        return Ok(true);
    }

    // 词法不等（绑定挂载、大小写/别名差异）：沿祖先链比对文件身份
    let Some(root_id) = file_id(&fs::metadata(&root)?) else {
        return Ok(false);
    };

    for ancestor in target.ancestors() {
        let Ok(metadata) = fs::metadata(ancestor) else {
            continue;
        };

        if file_id(&metadata) == Some(root_id) {
            return Ok(true);
        }
    }

    Ok(false)
}

/// 目标是否落在任一可写根之下。
pub fn is_writable(target: &Path, roots: &[PathBuf]) -> io::Result<bool> {
    for root in roots {
        if is_under(target, root)? {
            return Ok(true);
        }
    }

    Ok(false)
}

/// 词法包含：按组件逐段比较，`root` 用尽即算包含（含相等）。
fn is_lexically_under(target: &Path, root: &Path) -> bool {
    let mut target_components = target.components();
    let mut root_components = root.components();

    loop {
        match (root_components.next(), target_components.next()) {
            (None, _) => return true,
            (Some(_), None) => return false,
            (Some(root_part), Some(target_part)) => {
                if !component_eq(root_part, target_part) {
                    return false;
                }
            }
        }
    }
}

/// 平台相关的组件比较：Unix 区分大小写；Windows 不区分。
fn component_eq(left: Component<'_>, right: Component<'_>) -> bool {
    #[cfg(windows)]
    {
        left.as_os_str()
            .to_string_lossy()
            .eq_ignore_ascii_case(&right.as_os_str().to_string_lossy())
    }

    #[cfg(not(windows))]
    {
        left.as_os_str() == right.as_os_str()
    }
}

/// 文件身份：Unix 用 `dev + ino`；其它平台首版不做身份兜底（文档标注为已知限制）。
#[cfg(unix)]
fn file_id(metadata: &fs::Metadata) -> Option<(u64, u64)> {
    use std::os::unix::fs::MetadataExt;

    Some((metadata.dev(), metadata.ino()))
}

#[cfg(not(unix))]
fn file_id(_metadata: &fs::Metadata) -> Option<(u64, u64)> {
    None
}

fn invalid(message: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidInput, message)
}
