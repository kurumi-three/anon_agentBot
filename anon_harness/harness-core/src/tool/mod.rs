//! 工具容器：登记与取回（服务身份 `harness:tool`）。
//!
//! 与 [`proxy`](crate::proxy) 同构：宿主内置一份（[`SERVICE`]），启动时登记成服务，
//! 此后宿主与插件都经 [`service`] 从服务表取用，看到的是同一个实例、同一张表。
//!
//! 职责边界：容器只维护表与转发调用，不实现任何工具业务 —— 工具以独立 `static` 登记
//! 进来；宿主自带的两个文件工具（[`builtin::read_file`] / [`builtin::write_file`]）
//! 与插件工具走同一条路（与 `tui` 之于代理表同理）。

pub mod builtin;

use std::collections::HashMap;
use std::sync::{LazyLock, Mutex};

use harness_api::tool::{Tool, ToolService};

/// 模型可见名的上限：与 OpenAI 兼容协议的 `function.name` 约束一致（1..=64）。
const MAX_NAME_LEN: usize = 64;

/// 一条登记：工具 + 它的来源。
struct Entry {
    tool: &'static dyn Tool,
    /// 注册来源：插件名，或 core 注册内置件时的宿主名。
    plugin: &'static str,
}

/// 容器实现：名字 → 登记。
pub struct DefaultToolService {
    entries: Mutex<HashMap<&'static str, Entry>>,
}

impl DefaultToolService {
    pub fn new() -> Self {
        Self {
            entries: Mutex::new(HashMap::new()),
        }
    }
}

impl Default for DefaultToolService {
    fn default() -> Self {
        Self::new()
    }
}

impl ToolService for DefaultToolService {
    fn register(&self, tool: &'static dyn Tool, plugin: &'static str) -> bool {
        let name = tool.name();

        if !is_valid_name(name) {
            log::warn!(
                target: "tool",
                "工具登记被拒：名字非法「{name}」（{plugin}）—— 只允许 ASCII 字母、数字、\
                 下划线与连字符，且不超过 {MAX_NAME_LEN} 字节"
            );
            return false;
        }

        let replaced = self
            .entries
            .lock()
            .unwrap()
            .insert(name, Entry { tool, plugin });

        // 覆盖必须看得见：否则"哪个实现在位"由注册顺序默默决定
        if let Some(previous) = replaced {
            log::info!(
                target: "tool",
                "覆盖注册：{name}（{plugin} 覆盖了 {}）",
                previous.plugin,
            );
        }

        true
    }

    fn get(&self, name: &str) -> Option<&'static dyn Tool> {
        self.entries
            .lock()
            .unwrap()
            .get(name)
            .map(|entry| entry.tool)
    }

    fn list(&self) -> Vec<&'static dyn Tool> {
        let mut tools: Vec<&'static dyn Tool> = self
            .entries
            .lock()
            .unwrap()
            .values()
            .map(|entry| entry.tool)
            .collect();

        // 排序让请求体可复现：HashMap 的遍历顺序不稳定，直接吐出去会让缓存与诊断漂移
        tools.sort_unstable_by_key(|tool| tool.name());

        tools
    }
}

/// 宿主持有的唯一容器；启动时装进服务表，之后一律经 [`service`] 取用。
pub static SERVICE: LazyLock<DefaultToolService> = LazyLock::new(DefaultToolService::new);

/// 从服务表取容器：插件与宿主启动阶段走的是同一条路、同一个实例。
pub fn service() -> Result<&'static dyn ToolService, String> {
    let tools = unsafe { crate::service::get::<dyn ToolService>() };

    tools.ok_or_else(|| "工具容器不可用（服务表里没有 harness:tool）".to_string())
}

/// 已登记工具的一行清单（排序后），给启动日志与诊断用。
pub fn names_label() -> String {
    let tools = SERVICE.list();

    if tools.is_empty() {
        return "（无）".to_string();
    }

    tools
        .iter()
        .map(|tool| tool.name())
        .collect::<Vec<_>>()
        .join("、")
}

/// 执行前是否需要用户明确同意（TUI 的授权弹窗）。
///
/// 只认**有副作用**的内置工具：`write_file` / `edit_file` 会改动磁盘，`run_command` 会执行任意程序。
/// 插件工具暂不拦截 —— 工具契约里还没有权限声明，等它有了（`Tool::requires_approval`
/// 之类），这个函数改成读工具自报的值。
pub fn requires_approval(name: &str) -> bool {
    matches!(
        name,
        builtin::write_file::NAME | builtin::edit_file::NAME | builtin::run_command::NAME
    )
}

/// 工具名是否合法：ASCII 字母、数字、下划线、连字符，长度 1..=[`MAX_NAME_LEN`]。
///
/// 不合法就拒绝而不是改写：名字是模型回传时的匹配依据，容器替它改名等于让模型调不到。
fn is_valid_name(name: &str) -> bool {
    if name.is_empty() || name.len() > MAX_NAME_LEN {
        return false;
    }

    name.bytes()
        .all(|byte| byte.is_ascii_alphanumeric() || byte == b'_' || byte == b'-')
}
