//! 文件与目录的登记表：声明即登记、首次生成不覆盖、原子写、路径不可越界。

use std::collections::HashMap;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Component, Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{RwLock, RwLockWriteGuard};

use crate::NamespacedKey;

use super::error::FileError;
use super::spec::{EntryKind, FileSpec};

/// 宿主命名空间：它的条目直接放在数据目录根下。
pub const HOST_NAMESPACE: &str = "harness";

/// 非宿主命名空间（插件）的目录名。
pub const NAMESPACE_DIR: &str = "plugins";

/// 数据目录里的文件系统：登记表 + 统一纪律。
///
/// **声明即登记**：所有方法都收 [`FileSpec`]（通常是模块里的 `const`），第一次见到的声明
/// 自动进表，不需要单独的注册调用，也不会有「清单忘了改」的问题。
/// 同一身份被两份不同的声明使用时返回 [`FileError::Conflict`]。
///
/// 线程安全（内部 `RwLock`）；不含全局状态，因此同一进程里可以有多个实例
/// （测试、多实例、将来「一份数据目录一个实例」都能直接用）。
#[derive(Debug)]
pub struct FileManager {
    root: PathBuf,
    entries: RwLock<HashMap<NamespacedKey, Entry>>,
}

#[derive(Debug, Clone)]
struct Entry {
    path: PathBuf,
    kind: EntryKind,
    default: Option<String>,
}

impl FileManager {
    /// 以给定数据根目录建一个文件系统。
    ///
    /// 这里**不创建目录**：创建发生在 `ensure` 或写入时，读不到就是读不到。
    pub fn new(root: impl Into<PathBuf>) -> Self {
        Self {
            root: root.into(),
            entries: RwLock::new(HashMap::new()),
        }
    }

    /// 数据根目录。
    pub fn root(&self) -> &Path {
        &self.root
    }

    /// 条目路径（第一次见到的声明会自动登记）。
    pub fn path(&self, spec: &FileSpec) -> Result<PathBuf, FileError> {
        self.remember(spec)
    }

    /// 确保条目存在。
    ///
    /// - 目录：`create_dir_all`；
    /// - 文件：有默认内容才生成（**已存在绝不覆盖**），没有默认内容的文件（日志、缓存）什么都不做。
    pub fn ensure(&self, spec: &FileSpec) -> Result<(), FileError> {
        let path = self.remember(spec)?;

        if spec.kind == EntryKind::Directory {
            return fs::create_dir_all(&path).map_err(|source| FileError::Create {
                path: path.clone(),
                source,
            });
        }

        let Some(text) = spec.default.as_deref() else {
            return Ok(());
        };

        if path.exists() {
            return Ok(());
        }

        create_parent(&path)?;

        match OpenOptions::new().write(true).create_new(true).open(&path) {
            Ok(mut file) => {
                // 写了一半的文件不如不写：删掉，下次还能重新生成
                if let Err(source) = file.write_all(text.as_bytes()) {
                    let _ = fs::remove_file(&path);

                    return Err(FileError::Write { path, source });
                }

                Ok(())
            }
            // 另一个进程刚创建了它：谁写的算谁的，这里不算失败
            Err(source) if source.kind() == std::io::ErrorKind::AlreadyExists => Ok(()),
            Err(source) => Err(FileError::Write { path, source }),
        }
    }

    /// 一次性种子：**目录不存在**时创建它并写入种子文件；目录已存在则什么都不做。
    ///
    /// 与 [`ensure`](Self::ensure) 的差异是判断单位：`ensure` 按**文件**判断（文件被删就补回来），
    /// 这里按**目录**判断 —— 目录在，就说明用户已经为这一类条目表过态，里面缺文件是他的选择
    /// （例如「我不用默认提示词」），不该被框架悄悄补回来。
    ///
    /// 返回实际写入的条目路径；空表示目录本来就在、什么都没做。
    /// 崩溃安全与 `ensure` 一致：写一半失败就删掉，下次还能重新生成。
    pub fn seed(
        &self,
        dir: &FileSpec,
        files: &[&FileSpec],
    ) -> Result<Vec<&'static str>, FileError> {
        let path = self.path(dir)?;

        if path.exists() {
            return Ok(Vec::new());
        }

        fs::create_dir_all(&path).map_err(|source| FileError::Create {
            path: path.clone(),
            source,
        })?;

        let mut written = Vec::new();

        for file in files {
            let Some(text) = file.default.as_deref() else {
                continue;
            };

            let target = self.path(file)?;
            create_parent(&target)?;

            match OpenOptions::new()
                .write(true)
                .create_new(true)
                .open(&target)
            {
                Ok(mut handle) => {
                    if let Err(source) = handle.write_all(text.as_bytes()) {
                        let _ = fs::remove_file(&target);

                        return Err(FileError::Write {
                            path: target,
                            source,
                        });
                    }

                    written.push(file.path);
                }
                // 目录刚建好，理论上不会撞上；撞上说明别人写了，那就谁写的算谁的
                Err(source) if source.kind() == std::io::ErrorKind::AlreadyExists => {}
                Err(source) => {
                    return Err(FileError::Write {
                        path: target,
                        source,
                    });
                }
            }
        }

        Ok(written)
    }

    /// 读全文；文件不存在是 `Read` 错误。
    pub fn read(&self, spec: &FileSpec) -> Result<String, FileError> {
        let path = self.path(spec)?;

        fs::read_to_string(&path).map_err(|source| FileError::Read { path, source })
    }

    /// 原子覆盖写（同目录临时文件 + 改名）：要么旧内容，要么新内容，不会读到半截。
    pub fn write(&self, spec: &FileSpec, text: &str) -> Result<(), FileError> {
        let path = self.path(spec)?;
        create_parent(&path)?;

        atomic_write(&path, text)
    }

    /// 追加一行（自动补换行），给日志类文件用；父目录自动创建。
    pub fn append(&self, spec: &FileSpec, line: &str) -> Result<(), FileError> {
        let path = self.path(spec)?;
        create_parent(&path)?;

        let mut file = OpenOptions::new()
            .create(true)
            .append(true)
            .open(&path)
            .map_err(|source| FileError::Write {
                path: path.clone(),
                source,
            })?;

        let mut text = String::with_capacity(line.len() + 1);
        text.push_str(line);
        text.push('\n');

        file.write_all(text.as_bytes())
            .map_err(|source| FileError::Write { path, source })
    }

    /// 登记（或核对已有登记）并返回路径。
    fn remember(&self, spec: &FileSpec) -> Result<PathBuf, FileError> {
        let namespace = checked_owner(spec.id.key())?;
        let relative = checked_relative(spec.path)?;
        let path = owner_dir(&self.root, namespace).join(relative);

        let mut entries = self.entries_mut();

        if let Some(existing) = entries.get(&spec.id) {
            let same = existing.path == path
                && existing.kind == spec.kind
                && existing.default.as_deref() == spec.default.as_deref();

            if !same {
                return Err(FileError::Conflict {
                    id: spec.id.to_string(),
                });
            }

            return Ok(existing.path.clone());
        }

        entries.insert(
            spec.id,
            Entry {
                path: path.clone(),
                kind: spec.kind,
                default: spec.default.as_deref().map(str::to_string),
            },
        );

        Ok(path)
    }

    fn entries_mut(&self) -> RwLockWriteGuard<'_, HashMap<NamespacedKey, Entry>> {
        self.entries
            .write()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }
}

/// 命名空间校验：它会成为一个目录名，所以不能含分隔符，也不能是 `.` / `..`。
fn checked_owner(namespace: &'static str) -> Result<&'static str, FileError> {
    let invalid = namespace.is_empty()
        || namespace.contains('/')
        || namespace.contains('\\')
        || namespace == "."
        || namespace == "..";

    if invalid {
        return Err(FileError::InvalidOwner {
            owner: namespace.to_string(),
        });
    }

    Ok(namespace)
}

/// 相对路径校验：必须是纯相对路径（每段都是普通名字）。
fn checked_relative(path: &'static str) -> Result<&'static Path, FileError> {
    let relative = Path::new(path);

    let valid = !path.is_empty()
        && !relative.is_absolute()
        && relative
            .components()
            .all(|component| matches!(component, Component::Normal(_)));

    if !valid {
        return Err(FileError::InvalidPath {
            path: path.to_string(),
        });
    }

    Ok(relative)
}

/// 归属者目录：宿主在根下，其他命名空间在 `plugins/<命名空间>/`。
fn owner_dir(root: &Path, namespace: &str) -> PathBuf {
    if namespace == HOST_NAMESPACE {
        return root.to_path_buf();
    }

    root.join(NAMESPACE_DIR).join(namespace)
}

/// 建父目录（`create_dir_all` 语义，已存在无害）。
fn create_parent(path: &Path) -> Result<(), FileError> {
    let Some(parent) = path.parent() else {
        return Ok(());
    };

    fs::create_dir_all(parent).map_err(|source| FileError::Create {
        path: parent.to_path_buf(),
        source,
    })
}

/// 原子写：同目录临时文件 → 改名。失败时清掉临时文件。
fn atomic_write(path: &Path, text: &str) -> Result<(), FileError> {
    let temporary = temporary_sibling(path);

    if let Err(source) = fs::write(&temporary, text) {
        let _ = fs::remove_file(&temporary);

        return Err(FileError::Write {
            path: path.to_path_buf(),
            source,
        });
    }

    if let Err(source) = fs::rename(&temporary, path) {
        let _ = fs::remove_file(&temporary);

        return Err(FileError::Write {
            path: path.to_path_buf(),
            source,
        });
    }

    Ok(())
}

/// 同目录临时文件名：进程号 + 进程内计数器，避免并发写撞名。
fn temporary_sibling(path: &Path) -> PathBuf {
    static COUNTER: AtomicU64 = AtomicU64::new(0);

    let count = COUNTER.fetch_add(1, Ordering::Relaxed);
    let mut name = path
        .file_name()
        .map(|name| name.to_os_string())
        .unwrap_or_default();
    name.push(format!(".tmp.{}.{count}", std::process::id()));

    path.with_file_name(name)
}
