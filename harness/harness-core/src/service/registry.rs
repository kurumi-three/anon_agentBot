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

#[cfg(test)]
mod tests {
    use super::*;

    /// 用具体类型验证「类型擦除句柄取回来还是同一个实现」。
    struct Greeter(&'static str);

    impl Greeter {
        fn greet(&self) -> &'static str {
            self.0
        }
    }

    static SIMPLE: Greeter = Greeter("你好");
    static FANCY: Greeter = Greeter("贵安");

    const KEY: &str = "hello:greeter";

    fn greet_of(handle: RawService) -> &'static str {
        unsafe { handle.load::<Greeter>() }
            .expect("句柄应当取回实现")
            .greet()
    }

    #[test]
    fn higher_priority_replaces_lower() {
        let mut registry = ServiceRegistry::new();

        assert!(registry.register(KEY, RawService::store(&SIMPLE), 2));
        assert!(registry.register(KEY, RawService::store(&FANCY), 3));

        assert_eq!(greet_of(registry.get(KEY)), "贵安");
    }

    #[test]
    fn lower_priority_is_rejected() {
        let mut registry = ServiceRegistry::new();

        assert!(registry.register(KEY, RawService::store(&FANCY), 3));

        assert!(!registry.register(KEY, RawService::store(&SIMPLE), 2));
        assert_eq!(greet_of(registry.get(KEY)), "贵安");
    }

    #[test]
    fn unknown_key_returns_null_handle() {
        let registry = ServiceRegistry::new();

        assert!(registry.get("missing:service").is_null());
    }

    #[test]
    fn keys_are_sorted() {
        let mut registry = ServiceRegistry::new();

        registry.register("b:service", RawService::store(&SIMPLE), 2);
        registry.register("a:service", RawService::store(&SIMPLE), 2);

        assert_eq!(registry.keys(), vec!["a:service", "b:service"]);
    }
}
