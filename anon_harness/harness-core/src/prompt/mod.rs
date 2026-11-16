//! 系统提示：按槽位拼段（服务身份 `harness:prompt`）。
//!
//! ```text
//! 启动期（一次）   默认种子写入目录 → 段容器入服务表 → set_agent
//! 会话开始（一次） render()：agent 包正文 → catalog → 插件追加段
//! 调用期（按需）   模型调 use_pack → 正文进历史（不属于本模块）
//! ```
//!
//! **这里有渲染逻辑，没有提示词文本**：agent 规则、表达风格、任务流程都在
//! `~/.harness/{agents,characters,skills}/` 里，首次运行写入默认内容，之后归用户。
//!
//! 提示是**派生状态**：每次会话开始时由 [`render`] 组装一次，之后包通过 `use_pack`
//! 的正文追加进历史；约束（工具边界、审批、沙箱）始终在代码里，不在提示词里。
//!
//! 分工：契约（槽位 / 段 / 容器接口）在 [`harness_api::prompt`]，
//! 本模块负责**怎么拼**—— 槽位顺序、块分隔、agent 包取用、catalog 渲染。
//! 插件只能加段，不能改拼接规则，也不能冒用宿主段的保留名。
//!
//! catalog 只列 character 与 skill —— agent 级包只允许用户/配置选择，
//! 不进入模型可见的选项（`use_pack` 的 `kind` 枚举同样不含 agent）。

pub mod builtin;
mod container;

pub use container::SERVICE;
pub use harness_api::prompt::{PromptSection, PromptService, PromptSlot};

use crate::pack;

/// 指定 agent 包的环境变量；配置段 `prompt.agent` 没写时才读它。
///
/// 名字对应 `agents/<name>.md`。选择结果在启动时写进 [`PromptService::set_agent`]，
/// 运行期不再读环境变量（与数据目录的解析纪律一致）。
pub const ENV_AGENT: &str = "HARNESS_AGENT";

/// 从服务表取容器：宿主启动阶段与插件走的是同一条路、同一个实例。
pub fn service() -> Result<&'static dyn PromptService, String> {
    let prompts = unsafe { crate::service::get::<dyn PromptService>() };

    prompts.ok_or_else(|| "系统提示容器不可用（服务表里没有 harness:prompt）".to_string())
}

/// 组装会话起始的 system 提示。
///
/// 槽位顺序固定（[`PromptSlot::rank`]），块之间空一行：
///
/// 1. **agent**：`agents/` 里选中的包正文（配置 → 环境变量 → 缺省 `default`），随后是该槽位的插件段；
/// 2. **rules**：只有插件段 —— 宿主不写任何文本，全空时这一段就不存在；
/// 3. **catalog**：可用包清单 + 激活说明，随后是插件往该槽位加的段；
/// 4. **extra**：插件追加的补充（排在最后）。
///
/// 四段全空时返回空串：用户把三个目录清空就是「不要系统提示」，宿主不塞任何默认文案。
pub fn render(prompts: &dyn PromptService) -> String {
    let packs = pack::service();

    if let Err(error) = &packs {
        log::warn!(target: "prompt", "{error}（catalog 与 agent 包都取不到）");
    }

    let packs = packs.ok();
    let sections = prompts.list();
    let agent = builtin::selected_agent(packs, prompts.agent().as_deref());

    let mut blocks: Vec<String> = Vec::new();
    let mut catalog_lines = 0;

    // agent 槽：包正文在前，插件往这个槽位加的段随后（agent 级补充）
    if let Some(pack) = agent {
        blocks.push(pack.body.to_string());
    }

    push_sections(&mut blocks, &sections, PromptSlot::Agent);

    // rules 槽：宿主不留文本（默认纪律在 agents/default.md 里），只有插件补充
    push_sections(&mut blocks, &sections, PromptSlot::Rules);

    // catalog 槽：宿主动态生成（包清单可能被插件在 on_enable 里补登记）
    if let Some(packs) = packs {
        let catalog = builtin::catalog(packs);

        if !catalog.is_empty() {
            catalog_lines = catalog.lines().count();
            blocks.push(catalog);
        }
    }

    push_sections(&mut blocks, &sections, PromptSlot::Catalog);
    push_sections(&mut blocks, &sections, PromptSlot::Extra);

    let text = blocks.join("\n\n");

    // 提示词是调参的主要对象：全文只在 debug 级别落盘（HARNESS_LOG=debug），
    // 平时只留一行摘要，免得日志被几千字符撑爆。
    log::debug!(target: "prompt", "系统提示全文：\n{text}");

    log::info!(
        target: "prompt",
        "系统提示已组装：{} 字符，{} 块，登记段 {} 个，catalog {} 行{}",
        text.chars().count(),
        blocks.len(),
        sections.len(),
        catalog_lines,
        agent
            .map(|pack| format!("，agent {}", pack.name))
            .unwrap_or_default(),
    );

    text
}

/// 把一个槽位里登记的段按注册顺序拼进块列表。
fn push_sections(blocks: &mut Vec<String>, sections: &[&'static PromptSection], slot: PromptSlot) {
    for section in sections.iter().filter(|section| section.slot == slot) {
        blocks.push(block_of(section));
    }
}

/// 段 → 文本块；标题非空时渲染成 `## 标题`。
///
/// 宿主段与插件段共用这一条渲染规则：让模型能看出「这段属于哪一类约定」，
/// 也让不同来源的段在同一槽位里不糊成一团。
fn block_of(section: &PromptSection) -> String {
    if section.title.is_empty() {
        return section.body.to_string();
    }

    format!("## {}\n{}", section.title, section.body)
}
