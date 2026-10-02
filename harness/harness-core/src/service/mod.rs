//! 宿主的服务模块。
//!
//! - [`registry`]：服务注册表（数据结构）
//! - [`host`]：`HostApi` 的 C 函数实现（给插件用）
//! - 本文件：宿主自己的 Rust 入口
//!
//! 宿主**不注册**自己的服务（没有默认实现）—— 服务全部由插件提供。
//! 两边访问的是同一个 [`registry::REGISTRY`]，只是插件那边必须过 C ABI。

mod host;
mod registry;

pub(crate) use host::HOST_API;

use harness_api::ServiceProvider;

use self::registry::REGISTRY;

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
