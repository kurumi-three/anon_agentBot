//! `read_file`：读取 UTF-8 文本并返回带行号的窗口。
//!
//! 行为对齐 dsh 的 `read` 工具：一次只回一个窗口（默认 2000 行、50 KiB 输出上限），
//! 行号从 1 起、可用 `offset` 续读；文件过大时在**读之前**就拒绝 ——
//! `harness:fs` 只提供整文件读，没有流式接口，超限读进内存只会把宿主撑爆。

use std::path::Path;

use harness_api::tool::{Tool, ToolContext, ToolOutcome};
use serde::Deserialize;

use super::support;

/// 默认与最大返回行数。
const READ_LIMIT: usize = 2000;
/// 单行最大字符数：超出截断，避免一行巨长把窗口撑爆。
const MAX_LINE_CHARS: usize = 2000;
/// 窗口输出的字节上限。
const MAX_OUTPUT_BYTES: usize = 50 * 1024;
/// 整文件读取上限。
const MAX_FILE_BYTES: u64 = 8 * 1024 * 1024;

/// 内置工具实例（登记进 `harness:tool`）。
pub static TOOL: ReadFile = ReadFile;

/// 读取工具。
pub struct ReadFile;

#[derive(Debug, Deserialize)]
struct Args {
    /// 要读取的路径；相对路径按会话工作区解析。
    path: String,
    /// 从第几行开始（1 起），默认 1。
    offset: Option<usize>,
    /// 最多返回多少行，默认与上限都是 [`READ_LIMIT`]。
    limit: Option<usize>,
}

impl Tool for ReadFile {
    fn name(&self) -> &'static str {
        "read_file"
    }

    fn description(&self) -> &'static str {
        "读取 UTF-8 文本文件，返回带行号的内容。大文件用 offset / limit 分段续读。"
    }

    fn parameters(&self) -> &'static str {
        r#"{"type":"object","properties":{"path":{"type":"string","description":"要读取的文件路径；相对路径按沙箱工作区解析"},"offset":{"type":"integer","minimum":1,"description":"从第几行开始（1 起）；默认 1"},"limit":{"type":"integer","minimum":1,"maximum":2000,"description":"最多返回多少行；默认 2000"}},"required":["path"]}"#
    }

    fn execute(&self, arguments: &str, context: &ToolContext) -> ToolOutcome {
        match self.run(arguments, context) {
            Ok(content) => ToolOutcome::ok(content),
            Err(error) => ToolOutcome::failed(error),
        }
    }
}

impl ReadFile {
    fn run(&self, arguments: &str, context: &ToolContext) -> Result<String, String> {
        let args: Args = support::parse_args(arguments)?;

        let offset = args.offset.unwrap_or(1);
        let limit = args.limit.unwrap_or(READ_LIMIT);

        if offset == 0 {
            return Err("offset 必须从 1 开始".to_string());
        }

        if limit == 0 || limit > READ_LIMIT {
            return Err(format!("limit 必须在 1..={READ_LIMIT} 之间"));
        }

        let path = support::resolve_path(context.policy, &args.path)?;

        let fs = support::fs()?;
        let metadata = fs.stat(&path).map_err(|error| error.to_string())?;

        if metadata.is_dir {
            return Err(format!("目标是目录，不是文件：{}", path.display()));
        }

        if metadata.len > MAX_FILE_BYTES {
            return Err(format!(
                "文件过大（{} 字节，上限 {MAX_FILE_BYTES} 字节），请改用其它方式读取：{}",
                metadata.len,
                path.display()
            ));
        }

        let text = fs
            .read_text(&path, Some(context.policy))
            .map_err(|error| error.to_string())?;

        let window = build_window(&text, offset, limit);

        // 与 dsh 同口径：越过末尾算越界，但空文件的 offset=1 是合法的空窗口
        if offset > window.total_lines && !(window.total_lines == 0 && offset == 1) {
            return Err(format!(
                "offset {offset} 超出范围（文件共 {} 行）",
                window.total_lines
            ));
        }

        Ok(format_read(&path, offset, &window))
    }
}

/// 一个读窗口：选中行、文件总行数、是否因字节上限被截断。
struct Window {
    /// 选中的行（行号从 1 起，与文本原文对应）。
    lines: Vec<(usize, String)>,
    /// 文件总行数。
    total_lines: usize,
    /// 是否命中字节上限（后续行被跳过，但总行数照常数完）。
    truncated_by_bytes: bool,
}

/// 从整份文本里切出窗口：行上限、字节上限、单行长度上限依次生效。
fn build_window(text: &str, offset: usize, limit: usize) -> Window {
    let mut window = Window {
        lines: Vec::new(),
        total_lines: 0,
        truncated_by_bytes: false,
    };
    let mut output_bytes = 0;

    for (index, raw) in text.lines().enumerate() {
        let number = index + 1;
        window.total_lines = number;

        if window.truncated_by_bytes || number < offset || window.lines.len() >= limit {
            continue;
        }

        let line = truncate_line(raw);
        let bytes = line.len() + usize::from(!window.lines.is_empty());

        if output_bytes + bytes > MAX_OUTPUT_BYTES {
            window.truncated_by_bytes = true;
            continue;
        }

        output_bytes += bytes;
        window.lines.push((number, line));
    }

    window
}

/// 单行超长时截断并标注（按字符算，不按字节 —— CJK 一个字符占多字节）。
fn truncate_line(line: &str) -> String {
    match line.char_indices().nth(MAX_LINE_CHARS) {
        Some((index, _)) => format!("{}...（行已截断到 {MAX_LINE_CHARS} 字符）", &line[..index]),
        None => line.to_string(),
    }
}

/// 渲染模型可见的读信封：行号 + 续读提示。
fn format_read(path: &Path, offset: usize, window: &Window) -> String {
    let end_line = window
        .lines
        .last()
        .map(|(number, _)| *number)
        .unwrap_or_else(|| offset.saturating_sub(1));

    let footer = if window.truncated_by_bytes {
        format!(
            "（输出已达上限：显示第 {offset}-{end_line} 行，用 offset={} 继续）",
            end_line + 1
        )
    } else if end_line < window.total_lines {
        format!(
            "（显示第 {offset}-{end_line} 行，共 {} 行；用 offset={} 继续）",
            window.total_lines,
            end_line + 1
        )
    } else {
        format!("（文件结束 —— 共 {} 行）", window.total_lines)
    };

    let body = if window.lines.is_empty() {
        footer
    } else {
        let numbered = window
            .lines
            .iter()
            .map(|(number, text)| format!("{number}: {text}"))
            .collect::<Vec<_>>()
            .join("\n");

        format!("{numbered}\n\n{footer}")
    };

    support::envelope(path, &body)
}
