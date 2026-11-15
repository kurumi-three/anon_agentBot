//! 从数据目录加载包：`agents/`、`characters/`、`skills/` 下的 `*.md`。
//!
//! 文件格式（front matter 可选）：
//!
//! ```text
//! ---
//! summary: Rust 惯用风格
//! applies: *.rs, *.toml
//! ---
//! 正文……
//! ```
//!
//! - `summary` 缺省时取正文第一行（去掉 `#`）；
//! - `applies` 只是 catalog 里的提示，不做强制；
//! - 文件名（去扩展名）就是包名，同目录内唯一；
//! - front matter 未闭合时按正文处理并告警。
//!
//! 加载发生在启动期一次，读到的文本泄漏成 `'static`（与模型、插件句柄同一生命周期），
//! 因此 `Pack` 的字段可以保持 `&'static str`，不引入 drop glue。

use std::fs;
use std::path::Path;

use harness_api::config::FileManager;
use harness_api::pack::{Pack, PackKind, PackService};

use crate::config::files;

/// 文件加载的来源标记。
const SOURCE: &str = "local";

/// 包名上限：与工具名的协议约束一致，够用且不会在日志里撑行。
const MAX_NAME_LEN: usize = 64;

/// summary 的字符上限（CJK 按字符算）。
const MAX_SUMMARY_CHARS: usize = 120;

/// 一次加载的结果。
#[derive(Debug, Clone, Copy, Default)]
pub struct LoadReport {
    /// 成功登记的包数。
    pub loaded: usize,
    /// 解析失败或登记被拒的包数。
    pub failed: usize,
}

/// 加载三个目录下的全部包并登记进容器。
pub fn load(packs: &dyn PackService, files: &FileManager) -> LoadReport {
    let mut report = LoadReport::default();

    for (kind, spec) in [
        (PackKind::Agent, &files::AGENTS),
        (PackKind::Character, &files::CHARACTERS),
        (PackKind::Skill, &files::SKILLS),
    ] {
        load_kind(packs, files, kind, spec, &mut report);
    }

    report
}

/// 加载一个目录。
fn load_kind(
    packs: &dyn PackService,
    files: &FileManager,
    kind: PackKind,
    spec: &harness_api::config::FileSpec,
    report: &mut LoadReport,
) {
    let Ok(dir) = files.path(spec) else {
        log::warn!(target: "pack", "包目录路径不可用：{}", kind.as_str());
        return;
    };

    if let Err(error) = files.ensure(spec) {
        log::warn!(target: "pack", "包目录不可用（{}）：{error}", dir.display());
        return;
    }

    let entries = match fs::read_dir(&dir) {
        Ok(entries) => entries,
        Err(error) => {
            log::warn!(target: "pack", "包目录读取失败（{}）：{error}", dir.display());
            return;
        }
    };

    for entry in entries.flatten() {
        let path = entry.path();

        if path.extension().and_then(|ext| ext.to_str()) != Some("md") {
            continue;
        }

        match load_file(kind, &path) {
            Ok(pack) => {
                if packs.register(pack) {
                    report.loaded += 1;
                    log::info!(
                        target: "pack",
                        "包：{}/{} — {}",
                        pack.kind.as_str(),
                        pack.name,
                        pack.summary,
                    );
                } else {
                    report.failed += 1;
                }
            }
            Err(reason) => {
                report.failed += 1;
                log::warn!(target: "pack", "包跳过（{}）：{reason}", path.display());
            }
        }
    }
}

/// 读一个文件并解析成包。
fn load_file(kind: PackKind, path: &Path) -> Result<&'static Pack, String> {
    let name = path
        .file_stem()
        .and_then(|stem| stem.to_str())
        .ok_or_else(|| "文件名不是合法 UTF-8".to_string())?;

    if !valid_name(name) {
        return Err(format!(
            "包名「{name}」非法：只允许 ASCII 字母、数字、下划线与连字符，且不超过 {MAX_NAME_LEN} 字节"
        ));
    }

    let text = fs::read_to_string(path).map_err(|error| format!("读取失败：{error}"))?;

    let (meta, body, closed) = parse(&text);

    if !closed {
        return Err("front matter 未闭合（缺少结尾的 ---）".to_string());
    }

    let body = body.trim().to_string();

    if body.is_empty() {
        return Err("正文为空".to_string());
    }

    let summary = meta
        .summary
        .filter(|summary| !summary.trim().is_empty())
        .unwrap_or_else(|| first_line_summary(&body));

    let applies: Vec<&'static str> = meta.applies.into_iter().map(leak).collect();
    let applies: &'static [&'static str] = Box::leak(applies.into_boxed_slice());

    let pack: &'static Pack = Box::leak(Box::new(Pack {
        kind,
        name: leak(name.to_string()),
        summary: leak(summary),
        applies,
        body: leak(body),
        source: SOURCE,
    }));

    Ok(pack)
}

/// front matter 的解析结果。
#[derive(Default)]
struct Meta {
    summary: Option<String>,
    applies: Vec<String>,
}

/// 拆分 front matter 与正文；返回（元数据, 正文, 是否闭合）。
fn parse(text: &str) -> (Meta, String, bool) {
    let mut lines = text.lines();

    if lines.next() != Some("---") {
        return (Meta::default(), text.to_string(), true);
    }

    let mut meta = Meta::default();
    let mut body_lines: Vec<&str> = Vec::new();
    let mut in_header = true;
    let mut closed = false;

    for line in lines {
        if in_header {
            if line.trim() == "---" {
                in_header = false;
                closed = true;
                continue;
            }

            let Some((key, value)) = line.split_once(':') else {
                continue;
            };

            match key.trim().to_ascii_lowercase().as_str() {
                "summary" => meta.summary = Some(value.trim().to_string()),
                "applies" | "applies-to" => meta.applies = split_list(value),
                _ => {}
            }

            continue;
        }

        body_lines.push(line);
    }

    if !closed {
        // 元数据当正文没有意义，交给调用方按"没有 front matter"处理
        return (Meta::default(), text.to_string(), false);
    }

    (meta, body_lines.join("\n"), true)
}

/// `*.rs, *.c` → `["*.rs", "*.c"]`。
fn split_list(value: &str) -> Vec<String> {
    value
        .split(',')
        .map(str::trim)
        .filter(|item| !item.is_empty())
        .map(str::to_string)
        .collect()
}

/// 没有 summary 时，取正文第一行当摘要。
fn first_line_summary(body: &str) -> String {
    let line = body
        .lines()
        .find(|line| {
            let line = line.trim();

            !line.is_empty() && line != "---"
        })
        .unwrap_or("")
        .trim()
        .trim_start_matches('#')
        .trim();

    truncate(line, MAX_SUMMARY_CHARS)
}

/// 按字符截断（不按字节，避免切坏 CJK）。
fn truncate(text: &str, max: usize) -> String {
    if text.chars().count() <= max {
        return text.to_string();
    }

    let mut truncated: String = text.chars().take(max).collect();
    truncated.push('…');

    truncated
}

/// 包名约束：与工具名的协议约束一致。
fn valid_name(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= MAX_NAME_LEN
        && name
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || byte == b'_' || byte == b'-')
}

/// 启动期一次性泄漏：与模型、插件句柄同一生命周期。
fn leak(text: String) -> &'static str {
    Box::leak(text.into_boxed_str())
}
