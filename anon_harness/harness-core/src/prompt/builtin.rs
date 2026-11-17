//! 宿主侧的提示词材料：包 catalog + agent 包取用。
//!
//! **这里没有提示词文本**：agent 规则、表达风格、任务流程都在 `~/.harness/` 的三个目录里
//! （首次运行由 `config::seed_prompts` 写入默认内容，之后完全归用户）。
//! 本模块只负责两件不归用户的事：
//!
//! - **catalog**：把 `harness:pack` 里可激活的包渲染成一份清单（内容来自包本身）；
//! - **agent 包取用**：按当前选择取 `agents/<name>.md`，缺省用 `default`。
//!
//! 为什么 catalog 的说明文字还在代码里：那是 `use_pack` 工具契约的一部分，
//! 与工具描述同源（模型不看 catalog 也得知道工具怎么用），不是「默认提示词」。

use harness_api::pack::{Pack, PackKind, PackService};

/// 缺省生效的 agent 包名（`agents/default.md`）。
///
/// 没配 `prompt.agent`、也没设 `HARNESS_AGENT` 时用它；它不存在就**静默**不用 agent 规则 ——
/// 用户删掉 `default.md` 就是在说「我不要默认提示词」。
pub const DEFAULT_AGENT: &str = "default";

/// 按名字取 agent 包。
///
/// 三档回退，告警只发生在第一档：显式选择（配置 / 环境变量）找不到要告警并退到 `default`；
/// `default` 找不到是用户的正常选择（删掉就是不用），静默不动。
pub fn selected_agent(
    packs: Option<&dyn PackService>,
    name: Option<&str>,
) -> Option<&'static Pack> {
    let packs = packs?;
    let selected = name.map(str::trim).filter(|name| !name.is_empty());

    if let Some(name) = selected {
        if let Some(pack) = packs.get(PackKind::Agent, name) {
            return Some(pack);
        }

        log::warn!(target: "prompt", "选中的 agent 包不存在：{name}（回退到 default）");
    }

    packs.get(PackKind::Agent, DEFAULT_AGENT)
}

/// 把包目录渲染成 catalog 块；没有可选项时返回空串。
///
/// 只列 character 与 skill：agent 级包只允许用户/配置选择，不进模型可见的选项。
pub fn catalog(packs: &dyn PackService) -> String {
    let mut lines: Vec<String> = Vec::new();

    for kind in [PackKind::Character, PackKind::Skill] {
        for pack in packs.list(Some(kind)) {
            let applies = if pack.applies.is_empty() {
                String::new()
            } else {
                format!("（适用于 {}）", pack.applies.join("、"))
            };

            lines.push(format!(
                "- [{}] {} — {}{}",
                pack.kind.as_str(),
                pack.name,
                pack.description,
                applies,
            ));
        }
    }

    if lines.is_empty() {
        return String::new();
    }

    format!(
        "## 可用包（character / skill）\n{}\n用 `use_pack` 激活：`kind` 取 character 或 skill，\
         `name` 取上面的包名；同一 kind 后激活的包覆盖此前的。",
        lines.join("\n"),
    )
}
