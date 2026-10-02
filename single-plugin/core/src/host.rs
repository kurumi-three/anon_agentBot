//! 提供给插件的能力表实现（裸的 C ABI 层）。
//!
//! 宿主自己的 Rust 入口在 [`crate::service`]；两边访问的是同一个
//! [`crate::registry::REGISTRY`]，只是插件那边必须过 C ABI。

use api::{HostApi, RawService, RawStr, into_raw};

use crate::registry::REGISTRY;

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
