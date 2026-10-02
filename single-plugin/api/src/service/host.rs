//! 宿主能力表的访问（底层）。
//!
//! 面向插件作者的 API 在 [`crate::service`]；这里只管"怎么跟宿主说话"：
//! 保存能力表、调用它、归还内存。
//!
//! 为什么需要这一层：插件**不能**直接摸宿主的注册表或日志系统 ——
//! `static` 在宿主和插件里各有一份（rlib 被静态链接了两次），插件那份是空的。
//! 所以所有跟宿主打交道的事都必须走宿主给的能力表。

use std::sync::atomic::{AtomicPtr, Ordering};

use crate::abi::{HostApi, RawStr};

/// 宿主能力表。裸指针不是 Sync，所以用 AtomicPtr。
static HOST: AtomicPtr<HostApi> = AtomicPtr::new(std::ptr::null_mut());

/// 由 `export_plugin!` 生成的入口调用。
pub fn set_host(host: *const HostApi) {
    HOST.store(host as *mut HostApi, Ordering::Release);
}

/// 取宿主能力表；插件还没被宿主加载时是 `None`。
pub(crate) fn api() -> Option<&'static HostApi> {
    let ptr = HOST.load(Ordering::Acquire);
    if ptr.is_null() {
        return None;
    }

    // Safety: 宿主保证能力表在整个进程期内有效且不可变。
    Some(unsafe { &*ptr })
}

/// 写日志：宿主提供的通用能力。
pub fn log(message: &str) -> String {
    let Some(host) = api() else {
        return String::new();
    };

    let escaped = message.replace('\\', "\\\\").replace('"', "\\\"");

    let raw = unsafe {
        (host.log)(RawStr::borrowed(
            format!(r#"{{"message":"{escaped}"}}"#).as_bytes(),
        ))
    };

    let text = unsafe { raw.to_string_lossy() };
    unsafe { (host.release)(raw) };

    text
}
