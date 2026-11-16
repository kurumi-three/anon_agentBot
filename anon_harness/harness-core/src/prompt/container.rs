//! 段容器的默认实现（服务身份 `harness:prompt`）。
//!
//! 与 [`crate::pack`] / [`crate::tool`] 的容器同构：**容器先进服务表，内置段随后登记**，
//! 宿主与插件看到的是同一个实例、同一张表。
//!
//! 唯一的差异是保留名：工具与包允许同名接替，提示段不允许 —— 宿主写下的约束
//! 不能被插件替换掉（见 [`RESERVED`]）。插件仍然可以往任何槽位追加自己的段。

use std::sync::{LazyLock, Mutex, RwLock};

use harness_api::prompt::{PromptSection, PromptService, RESERVED};

/// 容器实现：段列表 + 当前 agent 选择。
pub struct DefaultPromptService {
    /// 登记顺序即同槽位内的渲染顺序：宿主内置段先登记，插件段随后追加。
    sections: Mutex<Vec<&'static PromptSection>>,
    /// 当前 agent 包名；`None` = 未显式选择（渲染时缺省用 `default`）。
    agent: RwLock<Option<String>>,
}

impl DefaultPromptService {
    /// 一张空表：内置段由宿主在启动阶段经 [`PromptService::register`] 登记。
    pub fn new() -> Self {
        Self {
            sections: Mutex::new(Vec::new()),
            agent: RwLock::new(None),
        }
    }
}

impl Default for DefaultPromptService {
    fn default() -> Self {
        Self::new()
    }
}

impl PromptService for DefaultPromptService {
    fn register(&self, section: &'static PromptSection) -> bool {
        let name = section.name.trim();

        if name.is_empty() {
            log::warn!(target: "prompt", "提示段登记被拒：名字为空（{}）", section.source);
            return false;
        }

        // 保留名不可覆盖：提示是纪律的出口，插件能补、不能改
        if RESERVED.contains(&name) {
            log::warn!(
                target: "prompt",
                "提示段登记被拒：{name} 是宿主保留名（{} 想覆盖它）",
                section.source,
            );
            return false;
        }

        let mut sections = self.sections.lock().unwrap();

        // 同名替换原位置：顺序不变，覆盖关系看得见
        if let Some(existing) = sections.iter_mut().find(|existing| existing.name == name) {
            let previous = *existing;
            *existing = section;

            log::info!(
                target: "prompt",
                "覆盖注册：{name}（{} 覆盖了 {}）",
                section.source,
                previous.source,
            );

            return true;
        }

        sections.push(section);
        true
    }

    fn list(&self) -> Vec<&'static PromptSection> {
        let mut sections = self.sections.lock().unwrap().clone();

        // 稳定排序：同槽位内保持注册顺序（宿主段因此天然排在同槽位的插件段之前）
        sections.sort_by_key(|section| section.slot.rank());
        sections
    }

    fn agent(&self) -> Option<String> {
        self.agent.read().unwrap().clone()
    }

    fn set_agent(&self, name: Option<&str>) {
        let name = name
            .map(str::trim)
            .filter(|name| !name.is_empty())
            .map(str::to_string);

        log::info!(
            target: "prompt",
            "agent 选择：{}",
            name.as_deref()
                .unwrap_or("（未选，缺省用 agents/default.md）"),
        );

        *self.agent.write().unwrap() = name;
    }
}

/// 宿主持有的唯一容器；启动时装进服务表，之后一律经 [`service`](crate::prompt::service) 取用。
pub static SERVICE: LazyLock<DefaultPromptService> = LazyLock::new(DefaultPromptService::new);
