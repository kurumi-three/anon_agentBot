//! 启动代理容器：登记与取回。
//!
//! 宿主内置一份（[`SERVICE`]），启动时登记成服务 `harness:proxy`；此后宿主与插件都经
//! [`service`] 从服务表取用，看到的是同一个实例、同一张表。

pub mod tui;

use std::collections::HashMap;
use std::sync::{LazyLock, Mutex};

use harness_api::proxy::{Proxy, ProxyService};

use crate::service;

/// 一条登记：启动方式 + 它的来源。
struct Entry {
    proxy: &'static dyn Proxy,
    /// 注册来源：插件名，或 core 注册时的宿主名。
    plugin: &'static str,
}

/// 容器实现：名字 → 登记。
pub struct DefaultProxyService {
    entries: Mutex<HashMap<&'static str, Entry>>,
}

impl DefaultProxyService {
    pub fn new() -> Self {
        Self {
            entries: Mutex::new(HashMap::new()),
        }
    }
}

impl Default for DefaultProxyService {
    fn default() -> Self {
        Self::new()
    }
}

impl ProxyService for DefaultProxyService {
    fn register(&self, proxy: &'static dyn Proxy, plugin: &'static str) {
        let name = proxy.name();

        if name.is_empty() {
            return;
        }

        let replaced = self
            .entries
            .lock()
            .unwrap()
            .insert(name, Entry { proxy, plugin });

        if let Some(previous) = replaced {
            log::info!(
                target: "proxy",
                "覆盖注册：{name}（{plugin} 覆盖了 {}）",
                previous.plugin,
            );
        }
    }

    fn get(&self, name: &str) -> Option<&'static dyn Proxy> {
        self.entries
            .lock()
            .unwrap()
            .get(name)
            .map(|entry| entry.proxy)
    }
}

/// 宿主持有的唯一容器；启动时装进服务表，之后一律经 [`service`] 取用。
pub static SERVICE: LazyLock<DefaultProxyService> = LazyLock::new(DefaultProxyService::new);

/// 从服务表取容器：插件与宿主启动阶段走的是同一条路、同一个实例。
pub fn service() -> Result<&'static dyn ProxyService, String> {
    let proxies = unsafe { service::get::<dyn ProxyService>() };

    proxies.ok_or_else(|| "代理容器不可用（服务表里没有 harness:proxy）".to_string())
}
