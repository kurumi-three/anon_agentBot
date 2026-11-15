//! `write_file`：整体覆盖或创建 UTF-8 文本文件。
//!
//! 行为对齐 dsh 的 `write` 工具：一次调用写完整内容，回一条确认信封（不回显内容）。
//! 写操作受 `harness:fs` 的围栏约束（只读模式直接拒绝、目标必须在可写根下）；
//! 父目录不存在时按需创建 —— dsh 的 `writeText` 也会创建父目录，否则模型会卡在
//! "目录不存在"，而当前还没有单独建目录的工具。

use std::path::Path;

use harness_api::sandbox::fs::{FileSystem, FsError};
use harness_api::tool::{Tool, ToolContext, ToolOutcome};
use serde::Deserialize;

use super::support;

/// 模型可见名。
pub const NAME: &str = "write_file";

/// 内置工具实例（登记进 `harness:tool`）。
pub static TOOL: WriteFile = WriteFile;

/// 写入工具。
pub struct WriteFile;

#[derive(Debug, Deserialize)]
struct Args {
    /// 要写入的路径；相对路径按会话工作区解析。
    path: String,
    /// 完整文本内容；空串表示写入空文件。
    content: String,
}

impl Tool for WriteFile {
    fn name(&self) -> &'static str {
        NAME
    }

    fn description(&self) -> &'static str {
        "创建或整体覆盖一个 UTF-8 文本文件；写入受沙箱可写根约束，父目录按需创建。"
    }

    fn parameters(&self) -> &'static str {
        r#"{"type":"object","properties":{"path":{"type":"string","description":"要写入的文件路径；相对路径按沙箱工作区解析"},"content":{"type":"string","description":"完整的 UTF-8 文本内容；空串表示写入空文件"}},"required":["path","content"]}"#
    }

    fn execute(&self, arguments: &str, context: &ToolContext) -> ToolOutcome {
        match self.run(arguments, context) {
            Ok(content) => ToolOutcome::ok(content),
            Err(error) => ToolOutcome::failed(error),
        }
    }
}

impl WriteFile {
    fn run(&self, arguments: &str, context: &ToolContext) -> Result<String, String> {
        let args: Args = support::parse_args(arguments)?;
        let path = support::resolve_path(context.policy, &args.path)?;

        let fs = support::fs()?;

        // 先看目标：目录不能当文件写；已存在则报告"更新"，否则"创建"
        let existed = match fs.stat(&path) {
            Ok(metadata) => {
                if metadata.is_dir {
                    return Err(format!("目标是目录，不能当文件写：{}", path.display()));
                }

                true
            }
            Err(FsError::NotFound { .. }) => false,
            Err(error) => return Err(error.to_string()),
        };

        ensure_parent(fs, &path, context)?;

        fs.write_text(&path, &args.content, Some(context.policy))
            .map_err(|error| error.to_string())?;

        let verb = if existed {
            "已更新文件"
        } else {
            "已创建文件"
        };

        Ok(support::envelope(
            &path,
            &format!("{verb}（{} 字节）", args.content.len()),
        ))
    }
}

/// 父目录不存在时按需创建。创建同样走 `harness:fs`，所以围栏照样生效。
fn ensure_parent(fs: &dyn FileSystem, path: &Path, context: &ToolContext) -> Result<(), String> {
    let Some(parent) = path.parent() else {
        return Ok(());
    };

    if parent.as_os_str().is_empty() {
        return Ok(());
    }

    match fs.stat(parent) {
        Ok(metadata) if metadata.is_dir => Ok(()),
        Ok(_) => Err(format!("父路径不是目录：{}", parent.display())),
        Err(FsError::NotFound { .. }) => fs
            .create_dir(parent, Some(context.policy))
            .map_err(|error| error.to_string()),
        Err(error) => Err(error.to_string()),
    }
}
