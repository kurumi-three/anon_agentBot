//! 本地 I/O：原子写与平台差异都收在这里。
//!
//! 原子写 = 同目录临时文件 + 改名。同目录是硬要求：跨文件系统改名不是原子的
//! （实际会退化成复制 + 删除），而且临时文件出现在别处会让围栏形同虚设。

use std::fs::{self, OpenOptions};
use std::io::{self, Write};
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};

/// 临时文件序号：同一进程内并发写同一目录也不会撞名。
static TEMPORARY_SEQUENCE: AtomicU64 = AtomicU64::new(1);

/// 原子写：内容要么完整可见，要么完全不可见（Unix）。
///
/// 权限跟随目标文件：目标已存在时先把临时文件设成同样的权限再改名，
/// 避免"临时文件比目标更宽松"（Unix 上用 `mode` + `set_permissions`，
/// 因为 `mode` 会被 umask 削掉）。目标不存在时按 `0o666 & !umask` 创建。
pub fn write_atomic(path: &Path, content: &[u8]) -> io::Result<()> {
    let parent = match path.parent() {
        Some(parent) if !parent.as_os_str().is_empty() => parent,
        _ => Path::new("."),
    };

    let name = path
        .file_name()
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "目标没有文件名"))?;

    let temporary = parent.join(format!(
        ".{}.harness-tmp-{}-{}",
        name.to_string_lossy(),
        std::process::id(),
        TEMPORARY_SEQUENCE.fetch_add(1, Ordering::Relaxed)
    ));

    // 目标已有权限（只在 Unix 上需要；Windows 首版不拷贝 ACL）
    #[cfg(unix)]
    let existing_mode = {
        use std::os::unix::fs::PermissionsExt;

        fs::metadata(path)
            .ok()
            .map(|metadata| metadata.permissions().mode() & 0o7777)
    };

    let mut options = OpenOptions::new();
    options.write(true).create_new(true);

    #[cfg(unix)]
    if let Some(mode) = existing_mode {
        use std::os::unix::fs::OpenOptionsExt;

        options.mode(mode);
    }

    // 建文件与改权限都算"准备阶段"：任何一步失败都要把临时文件清掉，
    // 不能只给写内容那一段兜底。
    let prepared = (|| -> io::Result<std::fs::File> {
        let file = options.open(&temporary)?;

        #[cfg(unix)]
        if let Some(mode) = existing_mode {
            use std::fs::Permissions;
            use std::os::unix::fs::PermissionsExt;

            fs::set_permissions(&temporary, Permissions::from_mode(mode))?;
        }

        Ok(file)
    })();

    let mut file = match prepared {
        Ok(file) => file,
        Err(error) => {
            let _ = fs::remove_file(&temporary);

            return Err(error);
        }
    };

    let result = (|| -> io::Result<()> {
        file.write_all(content)?;
        file.flush()?;
        drop(file);

        replace(&temporary, path)
    })();

    if result.is_err() {
        let _ = fs::remove_file(&temporary);
    }

    result
}

/// 用临时文件替换目标。
#[cfg(not(windows))]
fn replace(from: &Path, to: &Path) -> io::Result<()> {
    fs::rename(from, to)
}

/// Windows：目标存在时先删后改名（**非原子**，已知限制；后续换 `ReplaceFileW`）。
#[cfg(windows)]
fn replace(from: &Path, to: &Path) -> io::Result<()> {
    match fs::rename(from, to) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == io::ErrorKind::AlreadyExists => {
            fs::remove_file(to)?;
            fs::rename(from, to)
        }
        Err(error) => Err(error),
    }
}
