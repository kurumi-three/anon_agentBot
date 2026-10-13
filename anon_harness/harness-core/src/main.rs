//! 宿主入口：演示插件从加载到停用的完整链路。
//!
//! 链路：**准备数据目录**（`~/.harness` + 清单文件）→ 注册内置启动代理 →
//! 加载（交能力表、取函数表）→ 读元数据 → 启用（插件注册服务，也可以接替/新增启动代理）→
//! 查看可用启动方式 → **启动代理**（当前内置只有 `tui`）→ 停用。

pub mod context;
pub mod event;
mod host;
mod manifest;
mod paths;
mod plugin;
mod proxy;
mod service;

use self::plugin::LoadedPlugin;
use harness_api::LIFECYCLE_OK;
use harness_api::event::EventService;
use harness_api::event::example::ExampleEvent;
use std::path::PathBuf;

/// 未指定启动方式时用哪个代理。
const DEFAULT_PROXY: &str = "tui";

fn main() {
    // 0. 数据目录：确保 ~/.harness 存在；清单文件首次生成，之后读回校验
    if let Err(message) = prepare_home() {
        eprintln!("[宿主] {message}");
        return;
    }

    // 1. 注册宿主内置件：启动代理与事件服务
    //    事件服务与其它服务没有区别：这里注册的只是**默认实现**，插件注册同名身份即接替。
    //    宿主自己要用事件，也一律经 `service::get::<dyn EventService>()` 取，
    //    不直接依赖 DefaultEventService —— 否则插件接替后两边会看到两条不同的总线。
    proxy::register(&proxy::tui::TUI);
    println!("[宿主] 内置启动代理：{:?}", proxy::names());

    if !service::register::<dyn EventService>(&*event::DEFAULT_SERVICE) {
        eprintln!("[宿主] 事件服务注册失败（服务表不可用）");
        return;
    }

    // 2. 加载：宿主把能力表交进去，取回函数表与元数据
    let path = plugin_path();
    let loaded = match LoadedPlugin::load(&path) {
        Ok(loaded) => loaded,
        Err(error) => {
            eprintln!("[宿主] 加载失败（{}）：{error}", path.display());
            return;
        }
    };

    let info = loaded.info();
    println!(
        "[宿主] 已加载插件：{}（{}）",
        info.name,
        loaded.path().display()
    );
    println!(
        "        硬依赖：{:?}　软依赖：{:?}",
        info.depends, info.soft_depends
    );

    // 3. 生命周期按 load → enable → disable 走
    report("加载", loaded.on_load());
    report("启用", loaded.enable()); // 插件在这里注册服务，也可以接替/新增启动代理

    // 4. 两张表各自独立：service 表（插件之间取用）与 proxy 表（宿主启动用）
    println!("[宿主] 已注册服务：{:?}", service::names());
    println!("[宿主] 可用启动代理：{:?}", proxy::names());

    // 5. 事件贯通：宿主经服务表取事件服务，发一个示例事件 —— 插件的监听器应当收到
    //    （宿主自己也不持有实现：插件接替事件服务后，这里发的就归插件派发）
    let events = unsafe { service::get::<dyn EventService>() }.expect("事件服务已注册");
    let mut event = ExampleEvent::new("宿主启动完成");

    let emit_report = events.emit(&mut event);

    println!(
        "[宿主] 示例事件已派发：监听器 {} 个，被取消 {}（事件原文：{:?}）",
        emit_report.listeners, emit_report.cancelled, event.message
    );

    // 6. 插件全部就绪之后，再启动具体的启动代理（命令行参数，默认 tui）
    let kind = std::env::args()
        .nth(1)
        .unwrap_or_else(|| DEFAULT_PROXY.to_string());

    let Some(proxy) = proxy::get(&kind) else {
        eprintln!(
            "[宿主] 没有名为 {kind} 的启动代理；可用：{:?}",
            proxy::names()
        );
        return;
    };

    println!("[宿主] 启动代理：{kind}");
    proxy.start();

    // 7. 停用
    report("停用", loaded.disable());
}

/// 准备数据目录：创建 `~/.harness`，并保证清单文件可用（首次生成，之后读回）。
///
/// 失败不 panic：数据目录不可用时明确报错并退出，不带病往下跑。
fn prepare_home() -> Result<(), String> {
    let root = paths::ensure().map_err(|error| format!("数据目录不可用：{error}"))?;
    let manifest = manifest::ensure(&root).map_err(|error| format!("清单文件不可用：{error}"))?;

    println!("[宿主] 数据目录：{}", root.display());
    println!(
        "[宿主] 数据清单：{}（v{}，创建于 {} 秒）",
        manifest::path_at(&root).display(),
        manifest.version,
        manifest.created_at
    );

    Ok(())
}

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
