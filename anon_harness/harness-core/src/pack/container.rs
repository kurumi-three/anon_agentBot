//! 包容器的默认实现（服务身份 `harness:pack`）。
//!
//! 契约在 [`harness_api::pack`]，这里只放实现 —— 与
//! [`crate::provider`] 对 `ProviderService`、[`crate::tool`] 对 `ToolService` 的分工完全同构：
//! **容器先进服务表，内置件随后登记**，宿主与插件看到的是同一个实例、同一张表。
//!
//! 表语义与工具表一致：key 是 `(kind, name)`，同名覆盖并打印来源。
//! 包是数据，容器不做任何执行。

use std::collections::HashMap;
use std::sync::{LazyLock, Mutex};

use harness_api::pack::{Pack, PackKind, PackService};

/// 身份：类别 + 名字。来源不参与身份。
type Key = (PackKind, &'static str);

/// 容器实现：`(kind, name)` → 包。
pub struct DefaultPackService {
    entries: Mutex<HashMap<Key, &'static Pack>>,
}

impl DefaultPackService {
    /// 一张空表：内置包由宿主在启动阶段经 [`PackService::register`] 登记。
    pub fn new() -> Self {
        Self {
            entries: Mutex::new(HashMap::new()),
        }
    }
}

impl Default for DefaultPackService {
    fn default() -> Self {
        Self::new()
    }
}

impl PackService for DefaultPackService {
    fn register(&self, pack: &'static Pack) -> bool {
        if pack.name.is_empty() {
            log::warn!(target: "pack", "包登记被拒：名字为空（{}）", pack.source);
            return false;
        }

        let replaced = self
            .entries
            .lock()
            .unwrap()
            .insert((pack.kind, pack.name), pack);

        // 覆盖必须看得见：否则"哪个包在位"由注册顺序默默决定
        if let Some(previous) = replaced {
            log::info!(
                target: "pack",
                "覆盖注册：{}/{}（{} 覆盖了 {}）",
                pack.kind.as_str(),
                pack.name,
                pack.source,
                previous.source,
            );
        }

        true
    }

    fn get(&self, kind: PackKind, name: &str) -> Option<&'static Pack> {
        self.entries.lock().unwrap().get(&(kind, name)).copied()
    }

    fn list(&self, kind: Option<PackKind>) -> Vec<&'static Pack> {
        let mut packs: Vec<&'static Pack> = self
            .entries
            .lock()
            .unwrap()
            .values()
            .copied()
            .filter(|pack| kind.is_none_or(|wanted| pack.kind == wanted))
            .collect();

        packs.sort_unstable_by_key(|pack| (pack.kind.rank(), pack.name));
        packs
    }
}

/// 宿主持有的唯一容器；启动时装进服务表，之后一律经 [`service`](crate::pack::service) 取用。
pub static SERVICE: LazyLock<DefaultPackService> = LazyLock::new(DefaultPackService::new);
