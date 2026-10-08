//! 宿主入口：演示插件从加载到停用的完整链路。
//!
//! 链路：**准备数据目录**（`~/.harness` + 清单文件）→ 注册内置启动代理 →
//! 加载（交能力表、取函数表）→ 读元数据 → 启用（插件注册服务，也可以接替/新增启动代理）→
//! 查看可用启动方式 → **启动代理**（当前内置只有 `tui`）→ 停用。

pub mod context;
mod host;
mod manifest;
mod paths;
mod plugin;
mod proxy;
mod service;

use std::path::PathBuf;

use harness_api::LIFECYCLE_OK;

use self::plugin::LoadedPlugin;

fn main() {
    // 0. 数据目录：确保 ~/.harness 存在；清单文件首次生成，之后读回校验
    if let Err(message) = prepare_home() {
        eprintln!("[宿主] {message}");
        return;
    }

    // 1. 注册宿主内置的启动代理：目前只有一个 tui，直接点名注册
    //    （插件之后注册同名身份即可接替：同名覆盖）
    proxy::register(&proxy::tui::TUI);
    println!("[宿主] 内置启动代理：{:?}", proxy::names());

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

    // 5. 插件全部就绪之后，再启动具体的启动代理（命令行参数，默认 tui）
    start_proxy();

    // 6. 停用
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

/// 未指定启动方式时用哪个代理。
const DEFAULT_PROXY: &str = "tui";

/// 取出命令行指定的启动方式（默认 [`DEFAULT_PROXY`]）并启动它。
///
/// 代理可能来自宿主内置（`proxy/` 目录）或插件注册，这里只按名字取回 ——
/// 想加一种启动方式，写一个 `harness_api::proxy::Proxy` 实现并注册即可，本函数不用改。
fn start_proxy() {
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
