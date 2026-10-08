//! 数据目录清单：`~/.harness/harness.json`。
//!
//! 它是数据目录的「标记 + 格式版本声明」：首次运行生成，之后读回校验。
//! 之所以要版本号：将来改结构时按版本迁移，而不是静默丢弃读不懂的字段。
//!
//! 文件内容刻意保持少而易读，人可以直接打开看：
//!
//! ```json
//! {
//!   "version": 1,
//!   "name": "harness",
//!   "createdAt": 1759700000
//! }
//! ```

use std::error::Error;
use std::fmt;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};

use crate::paths;

/// 清单里的用途标识。
pub const NAME: &str = "harness";

/// 当前清单格式版本。
pub const FORMAT_VERSION: u32 = 1;

/// 清单内容。
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Manifest {
    /// 清单格式版本。
    pub version: u32,
    /// 数据目录用途标识，固定为 [`NAME`]。
    pub name: String,
    /// 首次创建时间（Unix 秒）。
    pub created_at: u64,
}

impl Manifest {
    /// 新建一份清单，创建时间取当前时间。
    pub fn new() -> Self {
        Self {
            version: FORMAT_VERSION,
            name: NAME.to_string(),
            created_at: now_seconds(),
        }
    }

    /// 是否由本模块写出：用途标识与格式版本都对得上。
    pub fn is_ours(&self) -> bool {
        self.name == NAME && self.version == FORMAT_VERSION
    }
}

impl Default for Manifest {
    fn default() -> Self {
        Self::new()
    }
}

/// 清单文件的失败原因。
#[derive(Debug)]
pub enum ManifestError {
    /// 读文件失败。
    Read { path: PathBuf, source: io::Error },
    /// 内容不是合法 JSON，或字段对不上。
    Parse {
        path: PathBuf,
        source: serde_json::Error,
    },
    /// 序列化失败（本模块自身的问题，不该发生）。
    Encode { source: serde_json::Error },
    /// 写文件失败。
    Write { path: PathBuf, source: io::Error },
    /// 文件存在，但不是本版本能认的清单：**拒绝而不是覆盖**，避免丢数据。
    Unsupported { path: PathBuf, found: String },
}

impl fmt::Display for ManifestError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Read { path, source } => {
                write!(formatter, "读取清单失败（{}）：{source}", path.display())
            }
            Self::Parse { path, source } => {
                write!(formatter, "解析清单失败（{}）：{source}", path.display())
            }
            Self::Encode { source } => write!(formatter, "序列化清单失败：{source}"),
            Self::Write { path, source } => {
                write!(formatter, "写入清单失败（{}）：{source}", path.display())
            }
            Self::Unsupported { path, found } => write!(
                formatter,
                "清单版本不受支持（{}）：{found}，当前期望 name={NAME} version={FORMAT_VERSION}",
                path.display()
            ),
        }
    }
}

impl Error for ManifestError {
    fn source(&self) -> Option<&(dyn Error + 'static)> {
        match self {
            Self::Read { source, .. } | Self::Write { source, .. } => Some(source),
            Self::Parse { source, .. } | Self::Encode { source } => Some(source),
            Self::Unsupported { .. } => None,
        }
    }
}

/// 清单文件在给定数据根目录下的路径。
pub fn path_at(root: &Path) -> PathBuf {
    paths::file_at(root, paths::MANIFEST_FILE)
}

/// 确保清单可用：不存在就生成，已存在就校验后读回。
pub fn ensure(root: &Path) -> Result<Manifest, ManifestError> {
    let path = path_at(root);

    if path.exists() {
        return load(&path);
    }

    let manifest = Manifest::new();
    save(&path, &manifest)?;

    Ok(manifest)
}

/// 读清单：读得到、解析得了、标识与版本对得上，才算成功。
pub fn load(path: &Path) -> Result<Manifest, ManifestError> {
    let text = fs::read_to_string(path).map_err(|source| ManifestError::Read {
        path: path.to_path_buf(),
        source,
    })?;

    let manifest: Manifest =
        serde_json::from_str(&text).map_err(|source| ManifestError::Parse {
            path: path.to_path_buf(),
            source,
        })?;

    if !manifest.is_ours() {
        return Err(ManifestError::Unsupported {
            path: path.to_path_buf(),
            found: format!("name={} version={}", manifest.name, manifest.version),
        });
    }

    Ok(manifest)
}

/// 写清单：缩进格式 + 末尾换行，方便人直接打开看。
pub fn save(path: &Path, manifest: &Manifest) -> Result<(), ManifestError> {
    let text = serde_json::to_string_pretty(manifest)
        .map_err(|source| ManifestError::Encode { source })?;

    fs::write(path, format!("{text}\n")).map_err(|source| ManifestError::Write {
        path: path.to_path_buf(),
        source,
    })
}

/// 当前 Unix 秒；时钟异常（早于纪元）时退回 0，不让读取路径因时间而失败。
fn now_seconds() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|elapsed| elapsed.as_secs())
        .unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::env;

    /// 每个测试用自己的临时目录，绝不碰真实家目录。
    fn temp_root(tag: &str) -> PathBuf {
        let unique = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("系统时间不该早于 Unix 纪元")
            .as_nanos();
        let root = env::temp_dir().join(format!("harness-manifest-{tag}-{unique}"));

        fs::create_dir_all(&root).expect("临时目录应当能创建");

        root
    }

    #[test]
    fn first_ensure_generates_the_file() {
        let root = temp_root("generate");
        let path = path_at(&root);

        assert!(!path.exists(), "前置条件：清单还不该存在");

        let manifest = ensure(&root).expect("首次 ensure 应当成功");

        assert!(path.is_file(), "首次 ensure 应当把清单写到磁盘");
        assert!(manifest.is_ours(), "生成的清单应当是本模块的：{manifest:?}");
        assert!(manifest.created_at > 0, "创建时间应当是有效的时间戳");
    }

    #[test]
    fn second_ensure_reads_the_existing_file_back() {
        let root = temp_root("read-back");

        let generated = ensure(&root).expect("首次 ensure 应当成功");
        let read_back = ensure(&root).expect("再次 ensure 应当读回已存在的清单");

        assert_eq!(generated, read_back, "已存在时应当原样读回，不重新生成");

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn file_is_readable_json_with_the_expected_shape() {
        let root = temp_root("shape");
        ensure(&root).expect("生成应当成功");

        let path = path_at(&root);
        let text = fs::read_to_string(&path).expect("清单应当可读");

        // 独立解析一次：证明「能读取」这条需求成立，而不是只能被本模块读懂
        let parsed: serde_json::Value = serde_json::from_str(&text).expect("清单应当是合法 JSON");
        assert_eq!(parsed["name"], NAME);
        assert_eq!(parsed["version"], FORMAT_VERSION);
        assert!(
            text.contains("\"createdAt\""),
            "字段名应当是可读的 camelCase：{text}"
        );

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn foreign_manifest_is_rejected_instead_of_overwritten() {
        let root = temp_root("foreign");
        let path = path_at(&root);
        fs::write(&path, "{\"version\":99,\"name\":\"other\",\"createdAt\":1}")
            .expect("写入外来清单应当成功");

        let error = ensure(&root).expect_err("外来清单应当被拒绝");

        assert!(
            matches!(error, ManifestError::Unsupported { .. }),
            "错误应当是 Unsupported：{error}"
        );
        assert_eq!(
            fs::read_to_string(&path).expect("原文件应当还在"),
            "{\"version\":99,\"name\":\"other\",\"createdAt\":1}",
            "被拒绝时不得覆盖原文件"
        );

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn broken_json_reports_a_parse_error_with_the_path() {
        let root = temp_root("broken");
        let path = path_at(&root);
        fs::write(&path, "{ this is not json").expect("写入坏文件应当成功");

        let error = load(&path).expect_err("坏 JSON 应当报解析错误");

        assert!(
            matches!(&error, ManifestError::Parse { path: reported, .. } if reported == &path),
            "解析错误应当带上文件路径：{error}"
        );

        let _ = fs::remove_dir_all(&root);
    }
}
