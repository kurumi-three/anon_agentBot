use crate::abi::RawService;
use crate::plugin::PluginContext;
use crate::proxy::{Proxy, ProxyIdentity};

/// 注册一个启动代理。
///
/// 返回 `false` 表示注册被拒（身份里的名字为空）。
///
/// 同名（归一化后）即同一种启动方式：后注册者**覆盖**先前的，宿主会打印被覆盖者。
/// 插件侧只有注册、没有查找 —— 查找是宿主的事。
pub fn register<P: Proxy + ProxyIdentity + 'static>(
    context: &PluginContext,
    proxy: &'static P,
) -> bool {
    // 进注册表的是类型擦除句柄：身份在编译期取，能力在运行期经 vtable 调用
    let erased: &'static dyn Proxy = proxy;

    context
        .proxies()
        .register(P::NAME, RawService::store(erased))
}
