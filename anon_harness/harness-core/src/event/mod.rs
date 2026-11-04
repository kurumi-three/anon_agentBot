//! 宿主的事件服务：服务表里的一个身份（`harness:event`），提供默认实现，可被插件接替。
//!
//! 一张 `事件标识 → 监听器列表` 的表：派发时按**优先级升序 → 注册先后**依次调用；
//! 同标识的监听器是**累积**的（与服务表「同名接替」的语义不同）。

use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{LazyLock, Mutex};

use harness_api::Priority;
use harness_api::event::{EmitReport, Event, EventId, EventListener, EventService};

/// 宿主提供的默认实现（服务表 `harness:event` 的初始提供者）。
pub static DEFAULT_SERVICE: LazyLock<DefaultEventService> = LazyLock::new(DefaultEventService::new);

/// 事件总线的默认实现。
pub struct DefaultEventService {
    entries: Mutex<HashMap<EventId, Vec<Entry>>>,
    sequence: AtomicU64,
}

/// 表里的一条监听器。
struct Entry {
    priority: Priority,
    /// 注册序号：同优先级时按它排序，保证顺序稳定。
    sequence: u64,
    listener: &'static dyn EventListener,
}

impl DefaultEventService {
    /// 空表。
    pub fn new() -> Self {
        Self {
            entries: Mutex::new(HashMap::new()),
            sequence: AtomicU64::new(1),
        }
    }
}

impl Default for DefaultEventService {
    fn default() -> Self {
        Self::new()
    }
}

impl EventService for DefaultEventService {
    fn register(
        &self,
        id: EventId,
        priority: Priority,
        listener: &'static dyn EventListener,
    ) -> bool {
        let entry = Entry {
            priority,
            sequence: self.sequence.fetch_add(1, Ordering::Relaxed),
            listener,
        };

        self.entries
            .lock()
            .unwrap()
            .entry(id)
            .or_default()
            .push(entry);

        true
    }

    fn unregister(&self, id: EventId, listener: &'static dyn EventListener) -> usize {
        let mut entries = self.entries.lock().unwrap();
        let Some(listeners) = entries.get_mut(&id) else {
            return 0;
        };

        let before = listeners.len();

        // 按身份（数据指针 + vtable 指针）匹配，而不是按值比较
        listeners.retain(|entry| !std::ptr::eq(entry.listener, listener));

        before - listeners.len()
    }

    fn emit(&self, event: &mut dyn Event) -> EmitReport {
        // **锁内只取快照，回调在锁外**：监听器是任意的第三方代码（插件），
        // 持锁回调会让「在回调里注册/注销/再派发」直接自锁死，
        // 而且监听器一 panic 就毒化这把锁，之后整条事件总线都会在 lock().unwrap() 上炸。
        // 监听器本身就是 `&'static dyn EventListener`，拷出去零成本。
        let mut ordered: Vec<(Priority, u64, &'static dyn EventListener)> = {
            let entries = self.entries.lock().unwrap();
            let Some(listeners) = entries.get(&event.id()) else {
                return EmitReport::default();
            };

            listeners
                .iter()
                .map(|entry| (entry.priority, entry.sequence, entry.listener))
                .collect()
        };

        // 优先级升序 → 同优先级按注册先后
        ordered.sort_by_key(|(priority, sequence, _)| (*priority as u32, *sequence));

        let mut report = EmitReport::default();
        for (_, _, listener) in ordered {
            listener.on_event(event);
            report.listeners += 1;
        }

        report.cancelled = event.cancel_slot().is_some_and(|slot| slot.is_cancelled());

        report
    }
}
