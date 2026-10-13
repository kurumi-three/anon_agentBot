//! 宿主能力表的访问（机制层）。
//!
//! `service` 与 `proxy` **各自**用它跟宿主说话，但两者互不依赖 ——
//! 这里只做一件事：保存宿主交进来的能力表，并调用它。
//!
//! 为什么需要这一层：插件**不能**直接摸宿主的注册表或日志系统 ——
//! `static` 在宿主和插件里各有一份（rlib 被静态链接了两次），插件那份是空的。
//! 所以所有跟宿主打交道的事都必须走宿主给的能力表。
//!
//! # 公开面
//!
//! - [`log`]：插件作者可直接调用。`service` 与 `proxy` 都从这里取，不再各自开窗；
//! - [`set_host`]：只给 `export_plugin!` 生成的入口用，插件作者不用碰；
//! - `api()`：crate 内部，供 `service` / `proxy` 的插件侧入口取能力表。

use std::sync::atomic::{AtomicPtr, Ordering};

use crate::abi::{HostApi, RawStr};

/// 宿主能力表。裸指针不是 Sync，所以用 AtomicPtr。
static HOST: AtomicPtr<HostApi> = AtomicPtr::new(std::ptr::null_mut());

/// 由 `export_plugin!` 生成的入口调用。
#[doc(hidden)]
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
///
/// 借用语义，宿主立即消费；插件还没被宿主加载时静默丢弃。
pub fn log(message: &str) {
    let Some(host) = api() else {
        return;
    };

    unsafe { (host.log)(RawStr::borrowed(message.as_bytes())) };
}
