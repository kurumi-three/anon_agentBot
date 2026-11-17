//! `use_pack`：激活 character / skill 包，把正文带进上下文。
//!
//! 正文以工具结果的形式进入历史：append-only、可审计、缓存友好；结果里同时给出包目录，
//! 同目录的其它文件（清单、脚本、模板）由模型用 `read_file` 按需读；
//! system 提示里已经声明「返回的正文是当前生效约定」，模型据此把它当指令而不是数据。
//!
//! `agent` 级包不在参数的 `kind` 枚举里，`execute` 里也再拒一次 ——
//! 模型不能自己选择/关闭 agent 约束。

use harness_api::pack::PackKind;
use harness_api::tool::{Tool, ToolContext, ToolOutcome};
use serde::Deserialize;

/// 内置工具实例（登记进 `harness:tool`）。
pub static TOOL: UsePack = UsePack;

/// 激活包的工具。
pub struct UsePack;

#[derive(Debug, Deserialize)]
struct Args {
    /// 包类型：`character` 或 `skill`。
    kind: String,
    /// 包名（取自 catalog）。
    name: String,
}

impl Tool for UsePack {
    fn name(&self) -> &'static str {
        "use_pack"
    }

    fn description(&self) -> &'static str {
        "激活 character（表达风格）或 skill（任务流程）包，返回其正文。\
         返回内容为当前生效约定，必须遵守；同一 kind 后激活者覆盖先前者。"
    }

    fn parameters(&self) -> &'static str {
        r#"{"type":"object","properties":{"kind":{"type":"string","enum":["character","skill"],"description":"包的类型：character=表达风格，skill=任务流程"},"name":{"type":"string","description":"包的名称，取自系统提示里的 catalog"}},"required":["kind","name"]}"#
    }

    fn execute(&self, arguments: &str, _context: &ToolContext<'_>) -> ToolOutcome {
        let args: Args = match serde_json::from_str(arguments) {
            Ok(args) => args,
            Err(error) => return ToolOutcome::failed(format!("参数非法：{error}")),
        };

        let Some(kind) = PackKind::from_name(args.kind.trim()) else {
            return ToolOutcome::failed(format!(
                "未知的包类型「{}」：只支持 character / skill",
                args.kind.trim()
            ));
        };

        // schema 里已经排除了 agent；这里再拒一次，防止调用方绕过 schema
        if kind == PackKind::Agent {
            return ToolOutcome::failed("agent 级包只能由用户或配置选择，模型不能激活");
        }

        let packs = match crate::pack::service() {
            Ok(packs) => packs,
            Err(error) => return ToolOutcome::failed(error),
        };

        let name = args.name.trim();

        let Some(pack) = packs.get(kind, name) else {
            let available = packs
                .list(Some(kind))
                .iter()
                .map(|pack| pack.name)
                .collect::<Vec<_>>()
                .join("、");

            let available = if available.is_empty() {
                "（无）".to_string()
            } else {
                available
            };

            return ToolOutcome::failed(format!(
                "没有名为「{name}」的 {} 包（可用：{available}）",
                kind.as_str()
            ));
        };

        // 目录一起给出去：同目录的其它文件模型可以用 read_file 按需读（技能包常带清单 / 脚本）
        let hint = if pack.dir.is_empty() {
            String::new()
        } else {
            format!(
                "目录：{}\n（主文件 {}，同目录其它文件可用 read_file 读）\n\n",
                pack.dir,
                pack.kind.main_file(),
            )
        };

        ToolOutcome::ok(format!(
            "【当前生效：{}/{}】\n{}{}",
            pack.kind.as_str(),
            pack.name,
            hint,
            pack.body,
        ))
    }
}
