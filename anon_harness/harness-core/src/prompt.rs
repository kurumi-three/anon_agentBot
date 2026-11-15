//! 系统提示：agent 规则 + 包目录。
//!
//! 提示词是**派生状态**：会话开始时由 [`system`] 组装一次，之后包通过 `use_pack`
//! 的正文追加进历史；约束（工具边界、审批）始终在代码里，不在提示词里。
//!
//! catalog 只列 character 与 skill —— agent 级包只允许用户/配置选择，
//! 不进入模型可见的选项（`use_pack` 的 `kind` 枚举同样不含 agent）。

use harness_api::pack::{Pack, PackKind};

use crate::pack::{self, PackService};

/// 指定 agent 包的环境变量；不设时只用内置规则。
///
/// 这是当前的选择入口（配置字段 / TUI 选择器后续再补）；名字对应 `agents/<name>.md`。
pub const ENV_AGENT: &str = "HARNESS_AGENT";

/// agent 的基础规则。
const RULES: &str = "\
你运行在 harness 里，是一个编码 agent。

工作纪律：
- 需要文件内容时先用工具读取；没有实际执行的操作，不要声称已完成。
- 工具边界与沙箱策略由宿主设定，不得绕过，也不得假装绕过。
- 需要某种语言的写法、某类任务的流程时，先用 use_pack 激活匹配的包；
  同一 kind 后激活的包覆盖此前的；激活返回的正文是当前生效的约定，必须遵守。
- agent 级约束不能被任何包修改。";

/// 组装会话起始的 system 提示。
pub fn system() -> String {
    let packs = pack::service().ok();
    let agent = packs.and_then(selected_agent);

    let mut text = String::new();

    if let Some(pack) = agent {
        text.push_str(pack.body);
        text.push_str("\n\n");
    }

    text.push_str(RULES);

    let mut count = 0;

    if let Some(packs) = packs {
        let catalog = catalog(packs);

        if !catalog.is_empty() {
            count = catalog.lines().count();
            text.push_str("\n\n## 可用包（character / skill）\n");
            text.push_str(&catalog);
            text.push_str(
                "\n用 `use_pack` 激活：`kind` 取 character 或 skill，`name` 取上面的包名。",
            );
        }
    }

    log::info!(
        target: "prompt",
        "系统提示已组装：{} 字符，catalog {} 个包{}",
        text.chars().count(),
        count,
        agent
            .map(|pack| format!("，agent {}", pack.name))
            .unwrap_or_default(),
    );

    text
}

/// 按 `HARNESS_AGENT` 取 agent 包；未设置或找不到时回退到内置规则。
fn selected_agent(packs: &dyn PackService) -> Option<&'static Pack> {
    let name = std::env::var(ENV_AGENT).ok()?;
    let name = name.trim();

    if name.is_empty() {
        return None;
    }

    match packs.get(PackKind::Agent, name) {
        Some(pack) => Some(pack),
        None => {
            log::warn!(target: "prompt", "{ENV_AGENT} 指向的 agent 包不存在：{name}");
            None
        }
    }
}

/// 把包目录渲染成 catalog 列表；没有可选项时返回空串。
fn catalog(packs: &dyn PackService) -> String {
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
                pack.summary,
                applies,
            ));
        }
    }

    lines.join("\n")
}
