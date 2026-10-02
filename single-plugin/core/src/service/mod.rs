//! 宿主的服务模块。
//!
//! - [`registry`]：服务注册表（数据结构）
//! - [`host`]：`HostApi` 的 C 函数实现（给插件用）
//! - 本文件：宿主自己的 Rust 入口
//!
//! 两边访问的是同一个 [`registry::REGISTRY`]，只是插件那边必须过 C ABI。

mod host;
mod registry;

pub(crate) use host::HOST_API;

use api::{Priority, RawService, ServiceProvider};

use self::registry::REGISTRY;

/// 宿主注册自己的服务（和插件走同一个注册表）。
///
/// 接口名从 [`ServiceProvider::NAME`] 自动取；用低优先级注册就等于给插件留出接替的位置。
pub fn register<T: ServiceProvider>(handle: &'static T, priority: Priority) -> bool {
    let accepted = REGISTRY
        .lock()
        .unwrap()
        .register(T::NAME, RawService::new(handle), priority as u32);

    if accepted {
        println!("  [宿主] 注册服务：{}（优先级 {}）", T::NAME, priority as u32);
    }

    accepted
}

/// 宿主取服务句柄 —— **类型本身就是 key**，不用写接口名。
///
/// ```ignore
/// let users: UserService = unsafe { service::get() }.unwrap();
/// ```
///
/// # Safety
/// 必须用注册时的同一类型。
pub unsafe fn get<T: ServiceProvider + Copy>() -> Option<T> {
    let raw = REGISTRY.lock().unwrap().get(T::NAME);

    if raw.is_null() {
        return None;
    }

    Some(unsafe { *(raw.ptr() as *const T) })
}

/// 已注册的服务接口名。
pub fn interfaces() -> Vec<String> {
    REGISTRY.lock().unwrap().interfaces()
}
