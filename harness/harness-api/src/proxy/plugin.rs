//! 插件侧的启动代理入口。
//!
//! 只有注册，**没有查找**：插件把启动方式登记给宿主就完成了，挑哪一种启动是宿主的事
//! （宿主侧入口在 `harness-core`）。这与 `service` 不同 —— 服务是插件之间互相取用的，
//! 所以那边两侧都有 `register` 与 `get`。
//!
//! 注册走宿主能力表（[`HostApi::register_proxy`](crate::abi::HostApi)），
//! 因为插件进程里的注册表是空副本（`static` 被链接了两次）。

use crate::abi::{RawService, RawStr};
use crate::host;
use crate::proxy::{Proxy, ProxyIdentity};

/// 注册一个启动代理；返回 `false` 表示宿主未就绪（插件的 `plugin_entry` 尚未握手）。
///
/// 注册按**名字**落表：`harness:tui` 与 `hello:tui` 是同一个 `tui`，后注册者覆盖前者。
/// 覆盖时宿主会记一条冲突警告，插件无需自己处理。
///
/// # Examples
///
/// ```no_run
/// use harness_api::NamespacedKey;
/// use harness_api::proxy::{self, Proxy, ProxyIdentity};
///
/// struct Tui;
///
/// impl Proxy for Tui {
///     fn start(&self) {
///         println!("hello world");
///     }
/// }
///
/// impl ProxyIdentity for Tui {
///     const NAME: NamespacedKey = NamespacedKey::new("harness", "tui");
/// }
///
/// // 在插件的 on_enable 里注册；宿主加载完插件后按 "tui" 取出来启动
/// assert!(proxy::register(&Tui));
/// ```
pub fn register<P: Proxy + ProxyIdentity + 'static>(proxy: &'static P) -> bool {
    let Some(host) = host::api() else {
        return false;
    };

    // 进注册表的是类型擦除句柄：身份在编译期取，能力在运行期经 vtable 调用
    let erased: &'static dyn Proxy = proxy;
    let key = P::NAME.to_string();

    let code = unsafe {
        (host.register_proxy)(RawStr::borrowed(key.as_bytes()), RawService::store(erased))
    };

    code == 0
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::NamespacedKey;

    struct Tui;

    impl Proxy for Tui {
        fn start(&self) {}
    }

    impl ProxyIdentity for Tui {
        const NAME: NamespacedKey = NamespacedKey::new("harness", "tui");
    }

    static TUI: Tui = Tui;

    #[test]
    fn identity_is_taken_from_the_concrete_type() {
        assert_eq!(<Tui as ProxyIdentity>::NAME.to_string(), "harness:tui");
        assert_eq!(<Tui as ProxyIdentity>::NAME.name(), "tui");
    }

    #[test]
    fn register_without_host_is_rejected() {
        assert!(!register(&TUI), "普通进程里没有宿主能力表，注册应当被拒");
    }
}
