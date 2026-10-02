//! 宿主侧的服务注册/取用入口（Rust API）。
//!
//! 和插件走的是同一个注册表 [`crate::registry::REGISTRY`]，
//! 只是插件那边要过 C ABI（见 [`crate::host`]）。

use api::{Priority, RawService, ServiceProvider};

use crate::registry::REGISTRY;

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
