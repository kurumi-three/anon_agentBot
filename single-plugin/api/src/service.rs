//! 服务的注册与查找 —— 插件作者主要用这个模块。
//!
//! 内部通过 [`crate::host`] 跟宿主的能力表打交道，但这些细节不对外暴露。
//! 接口名从 [`ServiceProvider::NAME`] 自动取，所以调用点不出现字符串。

use crate::abi::{RawService, RawStr};
use crate::host::api;
use crate::priority::Priority;
use crate::provider::ServiceProvider;

/// 注册一个服务实现（默认优先级）。
pub fn register<T: ServiceProvider>(handle: &'static T) -> bool {
    register_with(handle, Priority::Normal)
}

/// 用指定优先级注册一个服务实现。
///
/// 同名接口时，优先级高的接替优先级低的；返回 `false` 表示被拒绝。
pub fn register_with<T: ServiceProvider>(handle: &'static T, priority: Priority) -> bool {
    let Some(host) = api() else {
        return false;
    };

    let code = unsafe {
        (host.register_service)(
            RawStr::borrowed(T::NAME.as_bytes()),
            RawService::new(handle),
            priority as u32,
        )
    };

    code == 0
}

/// 取服务句柄 —— **类型本身就是 key**。
///
/// ```ignore
/// let users: UserService = unsafe { service::get() }.unwrap();
/// ```
///
/// # Safety
/// 必须用注册时的同一类型。
pub unsafe fn get<T: ServiceProvider + Copy>() -> Option<T> {
    let host = api()?;
    let ptr = unsafe { (host.get_service)(RawStr::borrowed(T::NAME.as_bytes())) }.ptr();

    if ptr.is_null() {
        return None;
    }

    Some(unsafe { *(ptr as *const T) })
}
