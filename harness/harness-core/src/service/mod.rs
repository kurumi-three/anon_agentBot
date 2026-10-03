//! 宿主的服务模块。
//!
//! - [`registry`]：服务注册表（数据结构）
//! - [`host`]：`HostApi` 的 C 函数实现（给插件用）
//! - 本文件：宿主自己的 Rust 入口
//!
//! 职责边界：宿主**不注册**自己的服务（没有默认实现），也**不调用**这些服务 ——
//! 服务全部由插件提供、插件之间互相取用，宿主只维护注册表并转发查找请求。
//! 两边访问的是同一个 [`registry::REGISTRY`]，只是插件那边必须过 C ABI。

mod host;
mod registry;

pub(crate) use host::HOST_API;

use harness_api::service::ServiceInterface;
use harness_api::{Priority, RawService};

use self::registry::REGISTRY;

/// 宿主注册一个服务实现（默认优先级）。
///
/// 插件侧注册走 `HostApi` 那条路（`harness_api::service::register`），这里是宿主在进程内直连注册表。
pub fn register<I: ?Sized + ServiceInterface>(service: &'static I) -> bool {
    register_with(service, Priority::Normal)
}

/// 用指定优先级注册；同名接口时 `priority >= 现有实现` 才接替。
pub fn register_with<I: ?Sized + ServiceInterface>(
    service: &'static I,
    priority: Priority,
) -> bool {
    REGISTRY
        .lock()
        .unwrap()
        .register(I::NAME, RawService::store(service), priority as u32)
}

/// 宿主取服务 —— 与插件侧同一套语义：**接口类型就是 key**。
///
/// ```ignore
/// let users = unsafe { service::get::<dyn UserService>() }.unwrap();
/// ```
///
/// # Safety
/// 必须与注册时的接口类型一致。
pub unsafe fn get<I: ?Sized + ServiceInterface>() -> Option<&'static I> {
    let raw = REGISTRY.lock().unwrap().get(I::NAME);

    unsafe { raw.load::<I>() }
}

/// 已注册的服务接口名（宿主侧诊断用：看看到底有哪些服务在位）。
pub fn interfaces() -> Vec<String> {
    REGISTRY.lock().unwrap().interfaces()
}
