//! 宿主入口：演示插件从加载到停用的完整链路。
//!
//! 链路：加载（交能力表、取函数表）→ 读元数据 → 启用（插件注册服务）
//! → 宿主查看服务表 → 停用。

pub mod context;
mod plugin;
mod service;

use std::path::PathBuf;

use harness_api::service::ServiceInterface;
use harness_api::{LIFECYCLE_OK, Priority};

use self::plugin::LoadedPlugin;

fn main() {
    let path = plugin_path();

    // 1. 加载：宿主把能力表交进去，取回函数表与元数据
    let loaded = match LoadedPlugin::load(&path) {
        Ok(loaded) => loaded,
        Err(error) => {
            eprintln!("[宿主] 加载失败（{}）：{error}", path.display());
            return;
        }
    };

    let meta = loaded.meta();
    println!(
        "[宿主] 已加载插件：{}（{}）",
        meta.name,
        loaded.path().display()
    );
    println!(
        "        硬依赖：{:?}　软依赖：{:?}",
        meta.depends, meta.soft_depends
    );

    // 2. 生命周期按 load → enable → disable 走
    report("加载", loaded.on_load());
    report("启用", loaded.enable());

    // 3. 服务表归宿主维护，服务本身由插件提供、插件之间互相取用
    println!("[宿主] 已注册服务：{:?}", service::interfaces());
    println!("[宿主] 宿主不调用这些服务，只负责注册表与转发；");
    println!("        示例只加载了一个插件，所以这里只看得见接口名。");

    // 4. 停用
    report("停用", loaded.disable());

    // 5. 服务机制验证（与上面无关，只证明「接口即 key」这件事成立）
    demo_service_interface();
}

/// 验证：注册的是实现，取用的是**接口**；换实现时使用方代码一个字都不用改。
///
/// 这是机制验证代码，不代表宿主应该注册业务服务（服务正常由插件提供）。
fn demo_service_interface() {
    println!("\n[宿主] —— 服务机制验证：按接口取，而不是按实现取 ——");

    if !service::register::<dyn Greeter>(&SIMPLE_GREETER) {
        println!("[宿主] 注册失败");
        return;
    }

    let greeter = unsafe { service::get::<dyn Greeter>() }.expect("刚注册的服务应当取得到");
    println!("[宿主] get::<dyn Greeter>() → {}", greeter.greet("世界"));

    // 同一个接口换个实现（优先级更高），使用方那两行一字不改
    service::register_with::<dyn Greeter>(&FANCY_GREETER, Priority::High);

    let greeter = unsafe { service::get::<dyn Greeter>() }.expect("接替后应当取得到");
    println!(
        "[宿主] 接替实现后 get::<dyn Greeter>() → {}",
        greeter.greet("世界")
    );
}

/// 示例接口：接口名挂在 `dyn Greeter` 上，实现类型不参与服务表。
trait Greeter {
    fn greet(&self, who: &str) -> String;
}

impl ServiceInterface for dyn Greeter + 'static {
    const NAME: &'static str = "harness:greeter";
}

struct SimpleGreeter;

impl Greeter for SimpleGreeter {
    fn greet(&self, who: &str) -> String {
        format!("你好，{who}")
    }
}

struct FancyGreeter;

impl Greeter for FancyGreeter {
    fn greet(&self, who: &str) -> String {
        format!("贵安，{who} 阁下")
    }
}

static SIMPLE_GREETER: SimpleGreeter = SimpleGreeter;
static FANCY_GREETER: FancyGreeter = FancyGreeter;

/// 把生命周期结果码翻成人话。
///
/// 插件内部 panic 不会让进程崩：`export_plugin!` 在插件侧已经兜住并转成了结果码。
fn report(action: &str, code: i32) {
    if code == LIFECYCLE_OK {
        println!("[宿主] {action}成功");
        return;
    }

    println!("[宿主] {action}失败：插件内部 panic 已被隔离（码 {code}）");
}

/// 插件产物：target/debug/libharness_example_plugin.so（Windows 上是 .dll）。
fn plugin_path() -> PathBuf {
    let name = format!(
        "{}harness_example_plugin{}",
        std::env::consts::DLL_PREFIX,
        std::env::consts::DLL_SUFFIX
    );

    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .join("target/debug")
        .join(name)
}
