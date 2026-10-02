//! 宿主的服务注册/取用入口 + 提供给插件的能力表。

use api::{HostApi, Priority, RawService, RawStr, into_raw};

use crate::registry::REGISTRY;

// ===================== 提供给插件的能力（HostApi） =====================

unsafe extern "C" fn host_log(args: RawStr) -> RawStr {
    let args = unsafe { args.to_string_lossy() };
    println!("      [插件日志] {args}");

    into_raw(r#"{"ok":true}"#.to_string())
}

unsafe extern "C" fn host_release(text: RawStr) {
    unsafe { api::from_raw(text) };
}

unsafe extern "C" fn host_register_service(
    interface: RawStr,
    handle: RawService,
    priority: u32,
) -> i32 {
    let interface = unsafe { interface.to_string_lossy() };

    if REGISTRY.lock().unwrap().register(&interface, handle, priority) {
        println!("      [宿主] 服务已注册：{interface}（优先级 {priority}）");
        return 0;
    }

    println!("      [宿主] 注册被拒（优先级不够）：{interface}");
    1
}

unsafe extern "C" fn host_get_service(interface: RawStr) -> RawService {
    let interface = unsafe { interface.to_string_lossy() };

    REGISTRY.lock().unwrap().get(&interface)
}

/// 交给插件的能力表。
pub static HOST_API: HostApi = HostApi {
    log: host_log,
    release: host_release,
    register_service: host_register_service,
    get_service: host_get_service,
};

// ===================== 宿主自己的入口 =====================

/// 宿主注册自己的服务（和插件走同一个注册表）。
///
/// 用低优先级注册就等于给插件留出接替的位置。
pub fn register<T>(interface: &str, handle: &'static T, priority: Priority) -> bool {
    let accepted = REGISTRY
        .lock()
        .unwrap()
        .register(interface, RawService::new(handle), priority as u32);

    if accepted {
        println!("  [宿主] 注册服务：{interface}（优先级 {}）", priority as u32);
    }

    accepted
}

/// 宿主按接口名取服务，并**强转**成具体类型。
///
/// # Safety
/// 必须用注册时的同一类型。
pub unsafe fn get<T: Copy>(interface: &str) -> Option<T> {
    let raw = unsafe { host_get_service(RawStr::borrowed(interface.as_bytes())) };

    if raw.is_null() {
        return None;
    }

    Some(unsafe { *(raw.ptr() as *const T) })
}

/// 已注册的服务接口名。
pub fn interfaces() -> Vec<String> {
    REGISTRY.lock().unwrap().interfaces()
}
