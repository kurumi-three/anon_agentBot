//! 启动代理：**启动方式本身**也是插件提供的。
//!
//! 与 [`service`](crate::service) 刻意分开，因为两者语义不同：
//!
//! | 维度 | `service` | `proxy` |
//! | --- | --- | --- |
//! | 身份挂载点 | 接口类型（`dyn XxxService`） | 具体类型（[`ProxyIdentity`]） |
//! | 表 key | 完整身份 `hello:greeter` | **归一化后的名字** `tui` |
//! | 命名空间作用 | 参与隔离（同名可并存） | 只作来源标注（同名即同一种启动方式） |
//! | 冲突处理 | 高优先级接替 | 一律覆盖 + 打印警告 |
//! | 实例模型 | 多实例 | 单实例 |
//! | 插件侧能力 | `register` + `unsafe get` | 只有 `register` |
//!
//! 为什么是两个 trait：被类型擦除存储的是 `&'static dyn Proxy`，而 `dyn` 兼容要求
//! trait 内没有关联常量（E0038）—— 身份只能落到单独的 [`ProxyIdentity`] 上。

pub mod plugin;

pub use plugin::register;

use crate::NamespacedKey;

/// 一种**启动方式**：被宿主选中后接管进程，直到它自己结束。
pub trait Proxy: Send + Sync {
    /// 启动这个代理。
    ///
    /// **约定：阻塞到这种启动方式结束**（TUI 到用户退出，将来的 web 到服务停止）。
    /// 宿主在它返回之后立刻做收尾（停用插件、恢复终端），提前返回等于让宿主以为已经结束。
    fn start(&self);
}

/// 启动代理的身份。
///
/// 表 key 取 [`NamespacedKey::name`]（最后一段）：`harness:tui` 与 `hello:tui`
/// 都归一化成 `tui`——同名即同一种启动方式，注册时覆盖并打印警告。
pub trait ProxyIdentity {
    /// 全局唯一的启动方式名（如 `harness:tui`）。
    const NAME: NamespacedKey;
}
