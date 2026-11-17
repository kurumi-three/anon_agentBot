//! `edit_file`：在现有文件里替换一段文本（一处或全部）。
//!
//! 行为对齐 dsh 的 `edit`：只换命中的那段，其余原样保留 —— 这是"改一笔"的最小动作，
//! 比整体重写省 token，也不会顺手把别处的改动冲掉。
//!
//! 两条纪律：
//! - **命中必须唯一**（除非 `replace_all`）：多处命中时改哪一处由模型自己补充上下文来定，
//!   工具替它猜只会让改错地方变成静默错误；
//! - 读与写都走 `harness:fs`（读拒绝名单、围栏、审计照样生效），不直接碰 `std::fs`。

use std::path::Path;

use harness_api::tool::{Tool, ToolContext, ToolOutcome};
use serde::Deserialize;

use super::support;

/// 模型可见名。
pub const NAME: &str = "edit_file";

/// 结果里回显的那一行最多多少字符。
const PREVIEW_CHARS: usize = 200;

/// 内置工具实例（登记进 `harness:tool`）。
pub static TOOL: EditFile = EditFile;

/// 替换工具。
pub struct EditFile;

#[derive(Debug, Deserialize)]
struct Args {
    /// 要改的路径；相对路径按会话工作区解析。
    path: String,
    /// 要替换掉的原文，必须与文件里的内容逐字符一致。
    old_string: String,
    /// 换上去的新文；空串表示删除这段。
    new_string: String,
    /// 命中多处时是否全部替换；默认 `false`（多处命中直接报错）。
    #[serde(default)]
    replace_all: bool,
}

impl Tool for EditFile {
    fn name(&self) -> &'static str {
        NAME
    }

    fn description(&self) -> &'static str {
        "在现有文件里做一次精确文本替换；old_string 必须在文件里唯一出现（除非 replace_all）。"
    }

    fn parameters(&self) -> &'static str {
        r#"{"type":"object","properties":{"path":{"type":"string","description":"要修改的文件路径；相对路径按沙箱工作区解析"},"old_string":{"type":"string","description":"要替换掉的原文，必须与文件内容逐字符一致（含缩进与空行）"},"new_string":{"type":"string","description":"替换后的新文本；空串表示删除 old_string"},"replace_all":{"type":"boolean","description":"命中多处时是否全部替换；默认 false，此时多处命中会报错"}},"required":["path","old_string","new_string"]}"#
    }

    fn execute(&self, arguments: &str, context: &ToolContext) -> ToolOutcome {
        match self.run(arguments, context) {
            Ok(content) => ToolOutcome::ok(content),
            Err(error) => ToolOutcome::failed(error),
        }
    }
}

impl EditFile {
    fn run(&self, arguments: &str, context: &ToolContext) -> Result<String, String> {
        let args: Args = support::parse_args(arguments)?;
        let path = support::resolve_path(context.policy, &args.path)?;

        let fs = support::fs()?;
        let before = fs
            .read_text(&path, Some(context.policy))
            .map_err(|error| error.to_string())?;

        let (after, hits) = super::splice::apply(
            &before,
            &args.old_string,
            &args.new_string,
            args.replace_all,
        )?;

        fs.write_text(&path, &after, Some(context.policy))
            .map_err(|error| error.to_string())?;

        Ok(report(&path, &before, &after, &args.old_string, hits))
    }
}

/// 模型可见结果：改了哪一行、改成什么样（不回显整个文件）。
///
/// 行号按替换后的文件算：`old` 首次出现的位置在替换前后是同一个下标，
/// 所以"新文本的起点"就是它，往上数换行即可。
fn report(path: &Path, before: &str, after: &str, old: &str, hits: usize) -> String {
    let at = before.find(old).unwrap_or(0);
    let line = after[..at.min(after.len())].matches('\n').count() + 1;
    let text = after
        .split('\n')
        .nth(line - 1)
        .unwrap_or("")
        .trim()
        .chars()
        .take(PREVIEW_CHARS)
        .collect::<String>();

    support::envelope(
        path,
        &format!(
            "已替换 {hits} 处（共 {} 行）\n第 {line} 行：{text}",
            after.matches('\n').count() + 1
        ),
    )
}
