//! 启动代理：宿主把**插件全部加载完成后**，按名字取出一个代理并启动它。
//!
//! 与 `service` **完全分开**：自己的身份 trait（[`ProxyIdentity`]）、自己的注册表、
//! 自己的能力表通道（`HostApi::register_proxy`），不借用 service 的任何东西。
//!
//! 启动方式（`tui` / `web` / …）由**插件注册**（宿主也自带一套内置代理），
//! 宿主不认识具体实现，只按名字挑选。
//!
//! # 启动方式是全局唯一的
//!
//! 一个宿主同一时刻只有一种启动方式，所以身份里的**命名空间不参与隔离**：
//! `harness:tui` 与 `hello:tui` 是同一个 `tui`，后注册者覆盖先注册者（宿主记录冲突警告）。
//! 命名空间在这里只作「来源标注」，让日志能说清谁覆盖了谁。
//!
//! 这一点与 `service` 刻意相反 —— 服务是同名接口可以并存的
//! （两个插件都叫 `greeter` 也不会互相顶替），因为服务是多实例、启动代理是单实例。
//!
//! # 文件分工
//!
//! - 本文件：契约（[`Proxy`] 能力 + [`ProxyIdentity`] 身份）；
//! - [`plugin`](crate::proxy::plugin)：插件侧入口（`register`），经宿主能力表落到宿主的表里。

pub mod plugin;

pub use plugin::register;

use crate::NamespacedKey;

/// 启动代理：一种启动方式的**能力**。
///
/// 它会被类型擦除存储（`&'static dyn Proxy`），所以这里不能放关联常量 ——
/// `dyn` 兼容要求 trait 里没有关联项。身份由 [`ProxyIdentity`] 承载。
pub trait Proxy {
    /// 启动这个代理，**阻塞到该启动方式结束**（TUI 到用户退出，将来的 web 到服务停止）。
    ///
    /// 没有返回值是刻意的：跨 dylib 的返回值只能是 C 兼容类型，而启动失败的说明
    /// 千差万别。约定由**实现自己报告失败**（写 stderr 或 `harness_api::host::log`），
    /// 宿主调用之后继续走自己的收尾流程（停用插件、退出）。
    fn start(&self);
}

/// 启动代理的**身份**：每个 proxy 实现必须给出自己的 [`NamespacedKey`]。
///
/// 与 `service` 的 [`ServiceInterface`](crate::service::ServiceInterface) 对应，
/// 区别有两处：
///
/// - 身份挂载点：service 挂在**接口类型**上（一个接口一个 key，多个实现共享）；
///   proxy 挂在**具体类型**上（一种启动方式一个类型）；
/// - 隔离语义：service 的命名空间参与隔离（同名可并存），
///   proxy 的命名空间**只作来源标注**（同名即同一启动方式，后注册者覆盖）。
pub trait ProxyIdentity {
    /// 启动方式身份：命名空间 + 启动方式名（如 `harness` + `tui`）。
    const NAME: NamespacedKey;
}
