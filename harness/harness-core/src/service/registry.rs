//! 服务注册表：按接口名存句柄（对应 Bukkit 的 `ServicesManager`）。
//!
//! 句柄是**类型擦除**的（[`RawService`]）—— 就像 Java 的 `Object` 引用。
//! 取出来时由调用方强转成具体类型。

use std::collections::HashMap;
use std::sync::{LazyLock, Mutex};

use harness_api::RawService;

struct Entry {
    handle: RawService,
    priority: u32,
}

pub struct ServiceRegistry {
    services: HashMap<String, Entry>,
}

impl ServiceRegistry {
    pub fn new() -> Self {
        Self {
            services: HashMap::new(),
        }
    }

    /// 注册服务。同名接口时，优先级 **>=** 现有实现才接替。
    ///
    /// 返回 `false` 表示优先级不够、被拒绝。
    pub fn register(&mut self, interface: &str, handle: RawService, priority: u32) -> bool {
        let accepted = match self.services.get(interface) {
            Some(existing) => priority >= existing.priority,
            None => true,
        };

        if !accepted {
            return false;
        }

        self.services.insert(
            interface.to_string(),
            Entry { handle, priority },
        );

        true
    }

    /// 取句柄；没有就返回 [`RawService::NULL`]。
    pub fn get(&self, interface: &str) -> RawService {
        self.services
            .get(interface)
            .map(|entry| entry.handle)
            .unwrap_or(RawService::NULL)
    }

    /// 已注册的接口名。
    pub fn interfaces(&self) -> Vec<String> {
        let mut names: Vec<String> = self.services.keys().cloned().collect();
        names.sort();
        names
    }
}

/// 全局服务注册表。宿主的 C 函数没有上下文，只能通过全局访问。
pub static REGISTRY: LazyLock<Mutex<ServiceRegistry>> =
    LazyLock::new(|| Mutex::new(ServiceRegistry::new()));
