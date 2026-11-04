//! 服务注册表：service 侧自己的表。
//!
//! 与 proxy 的表**刻意独立** —— 两者条目互不可见、互不共用，
//! 所以同名对象（哪怕都叫 `greeter` / `tui`）也不会互相干扰。

use std::collections::HashMap;
use std::sync::{LazyLock, Mutex};

use harness_api::RawService;

struct Entry {
    handle: RawService,
    priority: u32,
}

pub struct ServiceRegistry {
    entries: HashMap<String, Entry>,
}

impl ServiceRegistry {
    pub fn new() -> Self {
        Self {
            entries: HashMap::new(),
        }
    }

    /// 注册服务。同名 key 时优先级 **>=** 现有条目才接替。
    ///
    /// 返回 `false` 表示优先级不够、被拒绝。
    pub fn register(&mut self, key: &str, handle: RawService, priority: u32) -> bool {
        let accepted = match self.entries.get(key) {
            Some(existing) => priority >= existing.priority,
            None => true,
        };

        if !accepted {
            return false;
        }

        self.entries
            .insert(key.to_string(), Entry { handle, priority });

        true
    }

    /// 取句柄；没有就返回 [`RawService::NULL`]。
    pub fn get(&self, key: &str) -> RawService {
        self.entries
            .get(key)
            .map(|entry| entry.handle)
            .unwrap_or(RawService::NULL)
    }

    /// 已注册的 key（已排序）。
    pub fn keys(&self) -> Vec<String> {
        let mut keys: Vec<String> = self.entries.keys().cloned().collect();
        keys.sort();
        keys
    }
}

/// 全局服务注册表。宿主的 C 函数没有上下文，只能通过全局访问。
pub(crate) static SERVICE_REGISTRY: LazyLock<Mutex<ServiceRegistry>> =
    LazyLock::new(|| Mutex::new(ServiceRegistry::new()));
