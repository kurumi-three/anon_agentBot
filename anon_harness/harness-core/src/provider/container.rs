//! 提供商容器的默认实现（服务身份 `harness:provider`）。
//!
//! 契约在 [`harness_api::provider`]，这里只放实现 —— 与 [`crate::proxy`] 对
//! [`ProxyService`](harness_api::proxy::ProxyService)、[`crate::tool`] 对
//! [`ToolService`](harness_api::tool::ToolService) 的分工完全同构：
//! **容器先进服务表，内置件随后登记**，宿主与插件看到的是同一个实例、同一张表。
//!
//! 表语义与启动代理表、工具表一致：key 是名字（`kind`），同名覆盖 ——
//! 一种 `kind` 同时只有一个提供商在位。身份来源不同：提供商的 `kind` 由
//! [`Provider::kind`] 自带，不需要单独的身份 trait。
//!
//! 内置件**不在这里播种**：预置表与本地 llama 后端由 `main.rs` 在容器登记进服务表之后
//! 逐条登记（与内置工具、内置启动方式同一条纪律）。这样插件接替容器时，
//! 装配看到的也是服务表里那个实例，而不是某个绕过服务表的静态。

use std::collections::HashMap;
use std::sync::{LazyLock, Mutex};

use harness_api::provider::{Provider, ProviderService};

/// 一条登记：提供商 + 它的来源。
struct Entry {
    provider: &'static dyn Provider,
    /// 注册来源：插件名，或 core 注册时的宿主名。
    plugin: &'static str,
}

/// 容器实现：`kind` → 登记。
pub struct DefaultProviderService {
    entries: Mutex<HashMap<String, Entry>>,
}

impl DefaultProviderService {
    /// 一张空表：内置件由宿主在启动阶段经 [`ProviderService::register`] 登记。
    pub fn new() -> Self {
        Self {
            entries: Mutex::new(HashMap::new()),
        }
    }
}

impl Default for DefaultProviderService {
    fn default() -> Self {
        Self::new()
    }
}

impl ProviderService for DefaultProviderService {
    fn register(&self, provider: &'static dyn Provider, plugin: &'static str) -> bool {
        let kind = provider.kind();

        // `kind` 是配置里查表的键，空串会让它永远查不到、也不报错 —— 当场拒掉
        if kind.is_empty() {
            log::warn!(target: "provider", "提供商登记被拒：kind 为空（{plugin}）");
            return false;
        }

        let replaced = self
            .entries
            .lock()
            .unwrap()
            .insert(kind.to_string(), Entry { provider, plugin });

        // 覆盖必须看得见：否则"哪个实现在位"由注册顺序默默决定
        if let Some(previous) = replaced {
            log::info!(
                target: "provider",
                "覆盖注册：{kind}（{plugin} 覆盖了 {}）",
                previous.plugin,
            );
        }

        true
    }

    fn get(&self, kind: &str) -> Option<&'static dyn Provider> {
        self.entries
            .lock()
            .unwrap()
            .get(kind)
            .map(|entry| entry.provider)
    }

    fn kinds(&self) -> Vec<String> {
        let mut kinds: Vec<String> = self.entries.lock().unwrap().keys().cloned().collect();

        kinds.sort();
        kinds
    }
}

/// 宿主持有的唯一容器；启动时装进服务表，之后一律经 [`service`](crate::provider::service()) 取用。
pub static SERVICE: LazyLock<DefaultProviderService> = LazyLock::new(DefaultProviderService::new);
