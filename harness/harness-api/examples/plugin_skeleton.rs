//! 插件骨架示例：元数据 + 生命周期 + 服务注册，全用 `harness-api` 的公开接口。
//!
//! 运行：`cargo run --manifest-path harness/Cargo.toml -p harness-api --example plugin_skeleton`
//!
//! 注意：`service::register` 需要**宿主进程**才生效 —— 插件由宿主 `dlopen` 之后，
//! `plugin_entry` 会把宿主能力表交给它。所以在普通进程里运行本示例时，
//! 注册返回 `false`、`log` 静默丢弃，这正是「没有宿主就没有服务表」的预期行为。
//! 想看真实链路，用 `cargo run -p harness-core`（宿主加载 `harness-example-plugin`）。

use harness_api::NamespacedKey;
use harness_api::host::log;
use harness_api::plugin::{Plugin, PluginMeta};
use harness_api::service::{self, ServiceInterface};

/// 服务接口：身份挂在 `dyn` 类型上（命名空间 + 接口名）。
trait GreeterService {
    fn greet(&self, who: &str) -> String;
}

impl ServiceInterface for dyn GreeterService + 'static {
    const NAME: NamespacedKey = NamespacedKey::new("hello", "greeter");
}

struct SimpleGreeter;

impl GreeterService for SimpleGreeter {
    fn greet(&self, who: &str) -> String {
        format!("你好，{who}")
    }
}

static GREETER: SimpleGreeter = SimpleGreeter;

/// 插件本体：必须是 unit struct —— `export_plugin!` 要把它放进 `static`。
struct HelloPlugin;

impl Plugin for HelloPlugin {
    const PLUGIN_META: &'static PluginMeta = &PluginMeta {
        name: "hello",
        depends: &[],
        soft_depends: &[],
    };

    fn on_load(&self) {
        log("on_load：宿主能力表已就绪，此时就可以注册或查找服务");
    }

    fn on_enable(&self) {
        // 注册就一行：泛型参数是「接口」，实现类型不进服务表
        if !service::register::<dyn GreeterService>(&GREETER) {
            log("on_enable：注册被拒（宿主未就绪，或接口已被更高优先级占用）");
            return;
        }

        log("on_enable：greeter 已注册");
    }

    fn on_disable(&self) {
        log("on_disable：插件已停用");
    }
}

// 唯一必须写的一行：导出 plugin_abi_version 与 plugin_entry，并在插件侧兜住 panic。
harness_api::export_plugin!(HelloPlugin);

fn main() {
    let meta = <HelloPlugin as Plugin>::PLUGIN_META;
    println!("插件名：{}", meta.name);
    println!(
        "硬依赖：{:?}　软依赖：{:?}",
        meta.depends, meta.soft_depends
    );

    // 生命周期在宿主里由函数表调用；这里直接调等价于宿主的调用序列
    HelloPlugin.on_load();
    HelloPlugin.on_enable();

    let accepted = service::register::<dyn GreeterService>(&GREETER);
    println!("非宿主进程内的注册结果：{accepted}（在宿主里应当为 true）");

    // 按接口取用：宿主里会拿到实现，非宿主进程里是 None
    let text = unsafe { service::get::<dyn GreeterService>() }
        .map(|greeter| greeter.greet("世界"))
        .unwrap_or_else(|| "（非宿主进程，没有服务表）".to_string());
    println!("按接口试调用：{text}");

    assert!(!accepted, "普通进程里没有服务表，注册不应生效");
}
