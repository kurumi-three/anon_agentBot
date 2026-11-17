//! 本地模型目录的校验：权重目录里该有的文件，一个都不能少。
//!
//! 装配期就把"缺文件"报出来，别等到后台线程加载时才在日志里冒一句 ——
//! 那时用户已经在界面前面等了几秒，还不知道错在哪。

use std::path::{Path, PathBuf};

use harness_api::provider::{LoadError, LoadSpec};

/// 取模型目录，并确认必需文件都在。
///
/// `kind` 是提供商名（`bge` / `laya` / `qwen3`），只用于错误文案与日志。
pub fn required(spec: &LoadSpec, kind: &'static str, files: &[&str]) -> Result<PathBuf, LoadError> {
    let dir = spec.required_dir(kind)?;

    for name in files {
        if dir.join(name).is_file() {
            continue;
        }

        return Err(LoadError::Backend {
            kind: kind.to_string(),
            reason: format!("模型目录里缺 {name}（{}）", dir.display()),
        });
    }

    Ok(dir.to_path_buf())
}

/// 目录名：展示名用（`bge:模型目录名`），不参与身份判定。
pub fn dir_name(path: &Path) -> String {
    path.file_name()
        .and_then(|name| name.to_str())
        .map(str::to_string)
        .unwrap_or_else(|| path.display().to_string())
}
