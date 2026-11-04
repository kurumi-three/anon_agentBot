//! 启动代理：**启动方式本身**也是插件提供的。
//!
//! 与 [`service`](crate::service) 的区别：代理按**归一化名字**（`tui`）单实例覆盖，
//! 命名空间只作来源标注；服务按完整身份多实例、按优先级接替。
//! 身份落在单独的 [`ProxyIdentity`] 上：`dyn Proxy` 不能带关联常量（E0038）。

pub mod plugin;

pub use plugin::register;

use crate::NamespacedKey;

/// 一种**启动方式**：被宿主选中后接管进程，直到它自己结束。
pub trait Proxy: Send + Sync {
    /// 启动并**阻塞到这种启动方式结束**（TUI 到用户退出）。
    /// 宿主在它返回后立刻收尾（停用插件、恢复终端），提前返回等于谎报结束。
    fn start(&self);
}

/// 启动代理的身份：`harness:tui` 与 `hello:tui` 都归一化成 `tui`，同名即覆盖。
pub trait ProxyIdentity {
    /// 启动方式名（如 `harness:tui`）。
    const NAME: NamespacedKey;
}
