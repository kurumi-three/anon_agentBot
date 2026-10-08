//! 宿主交给插件的能力表实现（裸的 C ABI 层）。
//!
//! 四个字段分别落到两张**各自独立**的表：service 表与 proxy 表 —— 这里只做转发，
//! 不掺和两者的语义。宿主自己的 Rust 入口在 [`crate::service`] 与 [`crate::proxy`]。
//!
//! proxy 的注册在这里**归一化**：完整身份（`hello:web`）落表时只留名字（`web`），
//! 于是同名天然覆盖。规则本身在 [`crate::proxy::insert`]，宿主门面与这里共用一份。

use harness_api::{HostApi, RawService, RawStr};

use crate::service::registry::SERVICE_REGISTRY;

unsafe extern "C" fn host_log(message: RawStr) {
    let message = unsafe { message.to_string_lossy() };

    println!("        [插件日志] {message}");
}

unsafe extern "C" fn host_register_service(key: RawStr, handle: RawService, priority: u32) -> i32 {
    let key = unsafe { key.to_string_lossy() };

    if SERVICE_REGISTRY
        .lock()
        .unwrap()
        .register(&key, handle, priority)
    {
        println!("        [宿主] service 已注册：{key}");
        return 0;
    }

    println!("        [宿主] service 注册被拒：{key}");
    1
}

unsafe extern "C" fn host_get_service(key: RawStr) -> RawService {
    let key = unsafe { key.to_string_lossy() };

    SERVICE_REGISTRY.lock().unwrap().get(&key)
}

unsafe extern "C" fn host_register_proxy(key: RawStr, handle: RawService) -> i32 {
    let key = unsafe { key.to_string_lossy() };

    // 启动方式按名字唯一：完整身份（hello:web）归一化成名字（web）再落表
    let Some(name) = crate::proxy::key::name_of(&key) else {
        println!("[宿主] proxy 注册被拒：身份为空（{key}）");
        return 1;
    };

    crate::proxy::insert(name, handle, &key);
    0
}

/// 交给插件的能力表。
pub static HOST_API: HostApi = HostApi {
    log: host_log,
    register_service: host_register_service,
    get_service: host_get_service,
    register_proxy: host_register_proxy,
};
