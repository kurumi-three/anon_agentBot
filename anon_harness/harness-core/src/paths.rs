//! harness 数据目录（`~/.harness`）：解析、创建、给出文件路径。
//!
//! 解析顺序：`HARNESS_HOME` → `HOME`（Unix）→ `USERPROFILE`（Windows）。
//! 显式覆盖存在的意义有两个：测试不碰真实家目录、同一台机器上并存多份数据目录。
//!
//! 本模块只管「目录与路径」这一件事：清单文件、会话日志等各自成模块，路径都从这里取。

use std::env;
use std::error::Error;
use std::ffi::OsString;
use std::fmt;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};

/// 显式指定数据目录的环境变量。
pub const HOME_ENV: &str = "HARNESS_HOME";

/// 家目录下的默认目录名。
pub const DIR_NAME: &str = ".harness";

/// 清单文件名（数据目录自己的标记文件）。
pub const MANIFEST_FILE: &str = "harness.json";

/// 定位或创建数据目录时的失败原因。
#[derive(Debug)]
pub enum PathError {
    /// 三个来源都没有：无法定位家目录。
    NoHome,
    /// 创建目录失败（权限、只读挂载、同名文件占位……）。
    Create { path: PathBuf, source: io::Error },
}

impl fmt::Display for PathError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::NoHome => write!(
                formatter,
                "找不到家目录：请设置 {HOME_ENV}，或设置 HOME（Windows 上为 USERPROFILE）"
            ),
            Self::Create { path, source } => {
                write!(
                    formatter,
                    "创建数据目录失败（{}）：{source}",
                    path.display()
                )
            }
        }
    }
}

impl Error for PathError {
    fn source(&self) -> Option<&(dyn Error + 'static)> {
        match self {
            Self::NoHome => None,
            Self::Create { source, .. } => Some(source),
        }
    }
}

/// 数据根目录：只解析，不创建。
pub fn root() -> Result<PathBuf, PathError> {
    // 空值一律视为未设置：`HARNESS_HOME=` 不该把数据目录指到当前目录
    resolve(
        env::var_os(HOME_ENV).filter(|value| !value.is_empty()),
        env::var_os("HOME").filter(|value| !value.is_empty()),
        env::var_os("USERPROFILE").filter(|value| !value.is_empty()),
    )
}

/// 纯解析：显式覆盖 → `HOME` → `USERPROFILE`。
///
/// 抽成纯函数是为了可测：测试直接喂三个来源，不必改进程环境变量。
pub fn resolve(
    explicit: Option<OsString>,
    home: Option<OsString>,
    user_profile: Option<OsString>,
) -> Result<PathBuf, PathError> {
    match (explicit, home, user_profile) {
        (Some(explicit), _, _) => Ok(PathBuf::from(explicit)),
        (None, Some(home), _) => Ok(PathBuf::from(home).join(DIR_NAME)),
        (None, None, Some(profile)) => Ok(PathBuf::from(profile).join(DIR_NAME)),
        (None, None, None) => Err(PathError::NoHome),
    }
}

/// 确保数据根目录存在，返回解析出来的路径。
pub fn ensure() -> Result<PathBuf, PathError> {
    let root = root()?;
    ensure_at(&root)?;

    Ok(root)
}

/// 在指定目录上确保存在（`create_dir_all` 语义：中间层级一并创建）。
///
/// 与 [`ensure`] 分开，是为了让调用方与测试能注入自己的根目录，
/// 而不是被迫走进程环境变量。
pub fn ensure_at(root: &Path) -> Result<(), PathError> {
    fs::create_dir_all(root).map_err(|source| PathError::Create {
        path: root.to_path_buf(),
        source,
    })
}

/// 数据根目录下的文件路径：只拼路径，不创建任何东西。
pub fn file_at(root: &Path, name: &str) -> PathBuf {
    root.join(name)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    /// 每个测试用自己的临时目录，绝不碰真实家目录。
    fn temp_root(tag: &str) -> PathBuf {
        let unique = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("系统时间不该早于 Unix 纪元")
            .as_nanos();
        let root = env::temp_dir().join(format!("harness-paths-{tag}-{unique}"));

        fs::create_dir_all(&root).expect("临时目录应当能创建");

        root
    }

    #[test]
    fn explicit_home_is_used_as_is() {
        let resolved = resolve(
            Some(OsString::from("/tmp/explicit")),
            Some(OsString::from("/home/example")),
            Some(OsString::from("C:\\Users\\example")),
        )
        .expect("显式覆盖应当生效");

        assert_eq!(
            resolved,
            PathBuf::from("/tmp/explicit"),
            "显式覆盖应当直接作为数据目录，不再拼 .harness"
        );
    }

    #[test]
    fn home_gets_the_directory_name_appended() {
        let resolved =
            resolve(None, Some(OsString::from("/home/example")), None).expect("HOME 应当能解析");

        assert_eq!(resolved, PathBuf::from("/home/example").join(DIR_NAME));
    }

    #[test]
    fn windows_falls_back_to_user_profile() {
        let resolved = resolve(None, None, Some(OsString::from("C:\\Users\\example")))
            .expect("USERPROFILE 应当能解析");

        assert_eq!(
            resolved,
            PathBuf::from("C:\\Users\\example").join(DIR_NAME),
            "没有 HOME 时应当退回 USERPROFILE"
        );
    }

    #[test]
    fn no_home_at_all_is_a_structured_error() {
        let error = resolve(None, None, None).expect_err("三个来源都没有时应当报错");

        assert!(
            matches!(error, PathError::NoHome),
            "错误应当是 NoHome：{error}"
        );
    }

    #[test]
    fn ensure_at_creates_missing_parents() {
        let base = temp_root("nested");
        let root = base.join("a").join("b");

        assert!(!root.exists(), "前置条件：目录还不该存在");

        ensure_at(&root).expect("应当创建整条路径");

        assert!(root.is_dir(), "中间层级应当一并创建");
        assert!(
            ensure_at(&root).is_ok(),
            "已经存在时再调一次应当无害（幂等）"
        );

        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn file_at_only_joins_paths() {
        let root = PathBuf::from("/tmp/harness-root");
        let path = file_at(&root, MANIFEST_FILE);

        assert_eq!(path, root.join(MANIFEST_FILE));
        assert!(!path.exists(), "拼路径不该产生任何文件");
    }
}
