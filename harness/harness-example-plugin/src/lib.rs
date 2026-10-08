//! 示例插件。
//!
//! 演示三件事：
//! 1. **身份只在 `PluginMeta` 里声明一次** —— 不再另写 `ID` 常量；
//! 2. 生命周期只负责注册服务，能力全部通过服务接口提供；
//! 3. 插件作者不碰跨 dylib 的样板 —— `export_plugin!` 一行导出。
//!
//! 启动代理不在这里：宿主的**内置代理**在 `harness-core/src/proxy/`；
//! 插件若要接替或新增启动方式，用 `harness_api::proxy::register` 注册即可。

use harness_api::NamespacedKey;
use harness_api::host::log;
use harness_api::plugin::{Plugin, PluginMeta};
use harness_api::service::{self, ServiceInterface};

/// 示例服务接口：接口长什么样由它决定，接口名挂在这里。
///
/// 真实项目里这个 trait 属于「服务提供方发布的接口包」，宿主与其他插件共同依赖它，
/// 才写得出 `service::get::<dyn GreeterService>()`；示例放在插件内只为了少一个 crate。
pub trait GreeterService {
    fn greet(&self, who: &str) -> String;
}

impl ServiceInterface for dyn GreeterService + 'static {
    /// 身份 = 命名空间（插件名）+ 接口名。
    const NAME: NamespacedKey = NamespacedKey::new("hello", "greeter");
}

/// 示例实现：只写业务逻辑，不需要实现任何服务框架的 trait。
struct SimpleGreeter;

impl GreeterService for SimpleGreeter {
    fn greet(&self, who: &str) -> String {
        format!("你好，{who}")
    }
}

static GREETER: SimpleGreeter = SimpleGreeter;

/// 插件本体：unit struct，`export_plugin!` 会把它放进 `static`。
struct HelloPlugin;

impl Plugin for HelloPlugin {
    const PLUGIN_META: &'static PluginMeta = &PluginMeta {
        name: "hello",
        depends: &[],
        soft_depends: &[],
    };

    fn on_load(&self) {
        log("on_load：此时还没有注册任何服务");
    }

    fn on_enable(&self) {
        // 注册就一行：泛型参数是「接口」，实现类型不进服务表
        if !service::register::<dyn GreeterService>(&GREETER) {
            log("on_enable：greeter 服务注册被拒");
            return;
        }

        // 按接口取回刚注册的服务，验证 register → get 往返真的通。
        // 真实场景里是另一个插件依赖同一份接口包来取。
        let text =
            unsafe { service::get::<dyn GreeterService>() }.map(|greeter| greeter.greet("世界"));

        log(&format!("on_enable：greeter 已就绪，试调用 → {text:?}"));
    }

    fn on_disable(&self) {
        log("on_disable：插件已停用");
    }
}

// 唯一必须写的一行：导出 plugin_abi_version 与 plugin_entry，并在插件侧兜住 panic。
harness_api::export_plugin!(HelloPlugin);
