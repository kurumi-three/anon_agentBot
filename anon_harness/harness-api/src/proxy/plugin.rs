use crate::abi::{RawService, RawStr};
use crate::host;
use crate::proxy::{Proxy, ProxyIdentity};

/// 注册一个启动代理。
///
/// 返回 `false` 表示**宿主未就绪**（插件的 `plugin_entry` 尚未握手，没有能力表），
/// 此时没有发生任何注册。
///
/// 同名（归一化后）即同一种启动方式：后注册者**覆盖**先前的，宿主会打印被覆盖者。
/// 插件侧只有注册、没有查找 —— 查找是宿主的事。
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

    struct Nowhere;

    impl Proxy for Nowhere {
        fn start(&self) {}
    }

    impl ProxyIdentity for Nowhere {
        const NAME: NamespacedKey = NamespacedKey::new("test", "nowhere");
    }

    static NOWHERE: Nowhere = Nowhere;

    /// 没有宿主能力表时注册被拒 —— 与 service 侧同一条约定。
    #[test]
    fn registering_a_proxy_without_a_host_is_refused() {
        assert!(!register(&NOWHERE));
    }
}
