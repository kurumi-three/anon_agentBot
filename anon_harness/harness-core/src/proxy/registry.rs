//! 启动代理注册表：proxy 侧自己的表。
//!
//! 与 service 的表**刻意独立** —— 两者条目互不可见、互不共用。
//!
//! 表的 key 是**名字**（`tui`），不是完整身份：启动方式全局唯一，命名空间不参与隔离，
//! 只作为来源标注留在 [`Entry::origin`] 里，供覆盖时打日志。

use std::collections::HashMap;
use std::sync::{LazyLock, Mutex};

use harness_api::RawService;

/// 一次注册的结果。
#[derive(Debug, PartialEq, Eq)]
pub enum Outcome {
    /// 新条目。
    Inserted,
    /// 覆盖了同名条目；带上被覆盖者的完整身份（如 `harness:tui`），用于警告日志。
    Replaced { previous: String },
}

struct Entry {
    handle: RawService,
    /// 注册者的完整身份，只用于诊断（谁覆盖了谁）。
    origin: String,
}

pub struct ProxyRegistry {
    entries: HashMap<String, Entry>,
}

impl ProxyRegistry {
    pub fn new() -> Self {
        Self {
            entries: HashMap::new(),
        }
    }

    /// 注册（或覆盖）一个代理；`name` 是归一化后的名字，`origin` 是完整身份。
    ///
    /// 同名一律覆盖：没有优先级，也不需要 —— 启动方式本来就只有一个。
    pub fn register(&mut self, name: &str, handle: RawService, origin: &str) -> Outcome {
        let previous = self.entries.insert(
            name.to_string(),
            Entry {
                handle,
                origin: origin.to_string(),
            },
        );

        match previous {
            Some(entry) => Outcome::Replaced {
                previous: entry.origin,
            },
            None => Outcome::Inserted,
        }
    }

    /// 取句柄；没有就返回 [`RawService::NULL`]。
    pub fn get(&self, name: &str) -> RawService {
        self.entries
            .get(name)
            .map(|entry| entry.handle)
            .unwrap_or(RawService::NULL)
    }

    /// 已注册的名字（已排序）。
    pub fn names(&self) -> Vec<String> {
        let mut names: Vec<String> = self.entries.keys().cloned().collect();
        names.sort();
        names
    }
}

/// 全局代理注册表。宿主的 C 函数没有上下文，只能通过全局访问。
pub(crate) static PROXY_REGISTRY: LazyLock<Mutex<ProxyRegistry>> =
    LazyLock::new(|| Mutex::new(ProxyRegistry::new()));
