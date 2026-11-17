//! 从数据目录加载包：`agents/`、`characters/`、`skills/` 下的包目录。
//!
//! 格式参照 opencode / dsh 的 skill 规范：**一个包 = 一个目录**，目录名就是包名，
//! 正文在同名主文件里（[`PackKind::main_file`]：`AGENT.md` / `CHARACTER.md` / `SKILL.md`），
//! 目录里的其它文件由模型用 `read_file` 按需读。
//!
//! ```text
//! ~/.harness/skills/coding/SKILL.md
//! ~/.harness/skills/coding/checklist.md
//! ```
//!
//! 主文件的 front matter（全部可选）：
//!
//! ```text
//! ---
//! name: coding                 # 缺省取目录名；写了就以它为准
//! description: 编码规范与审查    # catalog 里给模型看的那句话（旧名 summary 仍认）
//! applies: *.rs, *.toml        # 只作 catalog 提示，不做强制
//! ---
//! 正文……
//! ```
//!
//! - 主文件名大小写不敏感（`SKILL.md` / `skill.md` 都认）；
//! - 一个目录里没有主文件、正文为空、`name` 非法都会被跳过并告警；
//! - 目录下的扁平 `<name>.md`（旧格式）不再支持，发现即告警并跳过。
//!
//! 加载发生在启动期一次，读到的文本泄漏成 `'static`（与模型、插件句柄同一生命周期），
//! 因此 `Pack` 的字段可以保持 `&'static str`，不引入 drop glue。

use std::fs;
use std::path::{Path, PathBuf};

use harness_api::config::FileManager;
use harness_api::pack::{Pack, PackKind, PackService};

use crate::config::files;
use crate::pack::MAX_NAME_LEN;

/// 文件加载的来源标记。
const SOURCE: &str = "local";

/// description 的字符上限（CJK 按字符算）。
const MAX_DESCRIPTION_CHARS: usize = 120;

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

        // 旧格式：扁平 <name>.md。已经在目录格式上，不再为它留兼容分支
        if path.is_file() {
            if path.extension().and_then(|ext| ext.to_str()) == Some("md") {
                log::warn!(
                    target: "pack",
                    "跳过旧格式包（{}）：现在一个包是一个目录，正文放进 <目录>/{}",
                    path.display(),
                    kind.main_file(),
                );
            }

            continue;
        }

        let Ok(metadata) = fs::symlink_metadata(&path) else {
            continue;
        };

        // 目录（含符号链接指向的目录）才算包
        if !path.is_dir() && !(metadata.file_type().is_symlink() && path.is_dir()) {
            continue;
        }

        match load_dir(kind, &path) {
            Ok(pack) => {
                if packs.register(pack) {
                    report.loaded += 1;
                    log::info!(
                        target: "pack",
                        "包：{}/{} — {}",
                        pack.kind.as_str(),
                        pack.name,
                        pack.description,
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

/// 读一个包目录并解析成包。
fn load_dir(kind: PackKind, dir: &Path) -> Result<&'static Pack, String> {
    let dir_name = dir
        .file_name()
        .and_then(|name| name.to_str())
        .ok_or_else(|| "目录名不是合法 UTF-8".to_string())?;

    let main = find_main(dir, kind.main_file())
        .ok_or_else(|| format!("目录里没有主文件 {}", kind.main_file()))?;

    let text = fs::read_to_string(&main).map_err(|error| format!("读取失败：{error}"))?;

    let (meta, body, closed) = parse(&text);

    if !closed {
        return Err("front matter 未闭合（缺少结尾的 ---）".to_string());
    }

    let body = body.trim().to_string();

    if body.is_empty() {
        return Err("正文为空".to_string());
    }

    // 名字以 front matter 为准：目录名只是缺省值
    let name = meta
        .name
        .filter(|name| !name.trim().is_empty())
        .unwrap_or_else(|| dir_name.to_string());
    let name = name.trim();

    if !crate::pack::valid_name(name) {
        return Err(format!(
            "包名「{name}」非法：只允许 ASCII 字母、数字、下划线与连字符，且不超过 {MAX_NAME_LEN} 字节"
        ));
    }

    let description: String = meta
        .description
        .filter(|description| !description.trim().is_empty())
        .unwrap_or_else(|| first_line_description(&body))
        .chars()
        .take(MAX_DESCRIPTION_CHARS)
        .collect();

    let applies: Vec<&'static str> = meta.applies.into_iter().map(leak).collect();
    let applies: &'static [&'static str] = Box::leak(applies.into_boxed_slice());

    let pack: &'static Pack = Box::leak(Box::new(Pack {
        kind,
        name: leak(name.to_string()),
        description: leak(description),
        applies,
        body: leak(body),
        dir: leak(dir.display().to_string()),
        source: SOURCE,
    }));

    Ok(pack)
}

/// 在包目录里找主文件：名字大小写不敏感，符号链接也算。
fn find_main(dir: &Path, main_file: &str) -> Option<PathBuf> {
    let entries = fs::read_dir(dir).ok()?;

    for entry in entries.flatten() {
        let path = entry.path();
        let matches = path
            .file_name()
            .and_then(|name| name.to_str())
            .is_some_and(|name| name.eq_ignore_ascii_case(main_file));

        if matches && path.is_file() {
            return Some(path);
        }
    }

    None
}

/// front matter 的解析结果。
#[derive(Default)]
struct Meta {
    name: Option<String>,
    description: Option<String>,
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
                "name" => meta.name = Some(unquote(value)),
                // `summary` 是旧字段名，规范叫 description
                "description" | "summary" => meta.description = Some(unquote(value)),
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

/// 去掉值两端的引号（YAML 里写成 `"多词描述"` 也认）。
fn unquote(value: &str) -> String {
    let value = value.trim();

    for quote in ['"', '\''] {
        if let Some(inner) = value
            .strip_prefix(quote)
            .and_then(|rest| rest.strip_suffix(quote))
        {
            return inner.trim().to_string();
        }
    }

    value.to_string()
}

/// `*.rs, *.c` → `["*.rs", "*.c"]`（逐项去引号：YAML 里写成 `"*.rs"` 也认）。
fn split_list(value: &str) -> Vec<String> {
    value
        .split(',')
        .map(unquote)
        .filter(|item| !item.is_empty())
        .collect()
}

/// 正文第一行（去掉 `#`）当 description。
fn first_line_description(body: &str) -> String {
    body.lines()
        .map(str::trim)
        .find(|line| !line.is_empty())
        .unwrap_or_default()
        .trim_start_matches('#')
        .trim()
        .to_string()
}

/// 泄漏成 `'static`：包与模型、插件句柄同一生命周期。
fn leak(text: String) -> &'static str {
    Box::leak(text.into_boxed_str())
}
