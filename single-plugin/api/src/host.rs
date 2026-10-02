//! 插件侧调用宿主的门面（插件作者不用碰 unsafe）。

use std::sync::atomic::{AtomicPtr, Ordering};

use crate::abi::{HostApi, RawService, RawStr};
use crate::priority::Priority;

/// 宿主能力表。裸指针不是 Sync，所以用 AtomicPtr。
static HOST: AtomicPtr<HostApi> = AtomicPtr::new(std::ptr::null_mut());

/// 由 `export_plugin!` 生成的入口调用。
pub fn set_host(host: *const HostApi) {
    HOST.store(host as *mut HostApi, Ordering::Release);
}

fn host() -> Option<&'static HostApi> {
    let ptr = HOST.load(Ordering::Acquire);
    if ptr.is_null() {
        return None;
    }

    // Safety: 宿主保证能力表在整个进程期内有效且不可变。
    Some(unsafe { &*ptr })
}

/// 写日志。
pub fn log(message: &str) -> String {
    let Some(api) = host() else {
        return String::new();
    };

    let escaped = message.replace('\\', "\\\\").replace('"', "\\\"");

    let raw = unsafe { (api.log)(RawStr::borrowed(format!(r#"{{"message":"{escaped}"}}"#).as_bytes())) };
    let text = unsafe { raw.to_string_lossy() };
    unsafe { (api.release)(raw) };

    text
}

/// 注册一个服务实现。
///
/// `handle` 必须是 `'static` 的（放 `static`，或 `Box::leak`）。
pub fn register<T>(interface: &str, handle: &'static T) -> bool {
    register_with(interface, handle, Priority::Normal)
}

/// 用指定优先级注册一个服务实现。
pub fn register_with<T>(interface: &str, handle: &'static T, priority: Priority) -> bool {
    let Some(api) = host() else {
        return false;
    };

    let code = unsafe {
        (api.register_service)(
            RawStr::borrowed(interface.as_bytes()),
            RawService::new(handle),
            priority as u32,
        )
    };

    code == 0
}

/// 按接口名取服务，并**强转**成具体类型。
///
/// 这就是 Java 的 `(UserService) servicesManager.get(...).getProvider()`
///
/// # Safety
/// 调用方必须用注册时的同一类型。
pub unsafe fn get<T: Copy>(interface: &str) -> Option<T> {
    let api = host()?;
    let ptr = unsafe { (api.get_service)(RawStr::borrowed(interface.as_bytes())) }.ptr();

    if ptr.is_null() {
        return None;
    }

    Some(unsafe { *(ptr as *const T) })
}
