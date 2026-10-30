//! 宿主入口：演示插件从加载到停用的完整链路。
//!
//! 链路：**准备数据目录**（`~/.harness` + 清单文件）→ 注册内置启动代理、事件服务与模型目录 →
//! 加载（交能力表、取函数表）→ 读元数据 → 启用（插件注册服务，也可以接替/新增启动代理）→
//! 查看可用启动方式 → **启动代理**（当前内置只有 `tui`）→ 停用。

mod agent;
pub mod config;
pub mod context;
pub mod event;
mod host;
mod manifest;
pub mod model;
mod paths;
mod plugin;
pub mod provider;
mod proxy;
mod service;

use self::config::AppConfig;
use self::plugin::LoadedPlugin;
use harness_api::LIFECYCLE_OK;
use harness_api::event::EventService;
use harness_api::event::agent::TurnStart;
use harness_api::model::protocol::{Answer, Question};
use harness_api::model::{KEY_DECISION, KEY_LLM, ModelRef, ModelService, ModelStatus};
use harness_api::provider::ProviderRegistry;
use std::path::PathBuf;

/// 未指定启动方式时用哪个代理。
const DEFAULT_PROXY: &str = "tui";

fn main() {
    // 托管型本地后端（llama-server）必须显式回收：模型是 `Box::leak` 的，`Drop` 不会跑。
    // 放在第一行，让下面所有 return 路径都走到它 —— 漏一条就留下一个孤儿进程。
    let _local_backends = LocalBackendGuard;

    // 0. 数据目录：确保 ~/.harness 存在；清单文件首次生成，之后读回校验
    let app = match prepare_home() {
        Ok(app) => app,
        Err(message) => {
            eprintln!("[宿主] {message}");
            return;
        }
    };

    // 1. 注册宿主内置件：启动代理、事件服务与模型目录
    //    两个服务与其它服务没有区别：这里注册的只是**默认实现**，插件注册同名身份即接替。
    //    宿主自己要用它们，也一律经 `service::get::<dyn ...>()` 取，不直接依赖具体实现 ——
    //    否则插件接替后两边会看到两份不同的表。
    proxy::register(&proxy::tui::TUI);
    println!("[宿主] 内置启动代理：{:?}", proxy::names());

    if !service::register::<dyn EventService>(&*event::DEFAULT_SERVICE) {
        eprintln!("[宿主] 事件服务注册失败（服务表不可用）");
        return;
    }

    // 模型目录的扩展点是"往目录里加模型"，而不是顶替目录本身
    if !service::register::<dyn ModelService>(&*model::DEFAULT_SERVICE) {
        eprintln!("[宿主] 模型目录注册失败（服务表不可用）");
        return;
    }

    // 提供商注册表：插件可自带一种后端，由宿主按配置（kind）调用它去装载。
    // 表里已有宿主的内置提供商（deepseek / jev），插件同 kind 即接替。
    if !service::register::<dyn ProviderRegistry>(&*provider::PROVIDER_REGISTRY) {
        eprintln!("[宿主] 提供商注册表注册失败（服务表不可用）");
        return;
    }

    let models = unsafe { service::get::<dyn ModelService>() }.expect("模型目录已注册");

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

    // 启用之后无论从哪条路离开（含两处提前 return：判别 key 类型不对、命令行代理名打错），
    // 停用都会被执行 —— 插件的收尾（撤服务、刷状态）不该被路径决定
    let _disable = DisableOnDrop(&loaded);

    // 装配期：在插件**之后**按配置装内置后端。
    //
    // 顺序是刻意的 —— 配置是用户显式写的，应当胜过插件自带的桩。
    // 但"谁在位"不靠顺序默认：同槽位有第二个提供者时，装配器会在报告里点名（`replaced`）。
    if app.models.is_empty() {
        println!("[宿主] 模型装配：配置无条目，全部走默认件");
    } else {
        for report in provider::assemble(&app, models) {
            println!("[宿主] 模型装配：{}", report.label());
        }
    }

    // 配置里没写生成后端时，看环境变量 —— "配了密钥就能聊"的开箱即用路径。
    // 写了 llm 槽位就以配置为准，不再看环境（显式配置胜过环境默认）。
    if !app.models.contains_key("llm")
        && let Some(llm) = provider::from_env()
    {
        models.register(KEY_LLM, ModelRef::Llm(llm));
        println!("[宿主] 生成后端：按环境变量接入（{}）", llm.label());
    }

    // 统一预热：托管型本地后端在这里**异步**拉起，冷启动不占首个请求；
    // 远端后端只是刷新一次探活。降级件是空操作。
    models.prewarm();

    // 4. 两张表各自独立：service 表（插件之间取用）与 proxy 表（宿主启动用）
    println!("[宿主] 已注册服务：{:?}", service::names());
    println!("[宿主] 可用启动代理：{:?}", proxy::names());
    println!(
        "[宿主] 已知提供商：{:?}",
        provider::PROVIDER_REGISTRY.kinds()
    );

    // 模型目录：宿主同样经服务表取，不持有 DefaultModelService
    println!(
        "[宿主] 模型目录：{}",
        models
            .status()
            .iter()
            .map(ModelStatus::label)
            .collect::<Vec<_>>()
            .join("　")
    );

    // 生成后端是谁在位：装配可能来自配置、环境变量或目录默认件，说清楚才好排查
    if let Some(ModelRef::Llm(model)) = models.get(KEY_LLM) {
        println!(
            "[宿主] 生成后端：{}（联网 {}）",
            model.label(),
            model.is_live()
        );
    }

    // 跨 dylib 探针：插件登记的模型由**宿主**调用，返回的 Answers 里有 String ——
    // 内存由插件分配、由宿主释放。这一行跑通才说明契约类型真的跨得过边界。
    let ModelRef::Decision(decision) = models.get(KEY_DECISION).expect("canonical 判别 key 恒在")
    else {
        eprintln!("[宿主] harness:decision 不是判别模型");
        return;
    };

    match decision.decide("宿主侧探针", &[Question::noul("probe", "示例探针")]) {
        Some(answers) => println!(
            "[宿主] 判别模型往返：{} 条作答，置信度 {:?}",
            answers.len(),
            answers.get("probe").map(Answer::confidence)
        ),
        None => println!("[宿主] 判别模型未接入（走降级路径）"),
    }

    // 5. 事件贯通：宿主经服务表取事件服务，发一个 agent 对话事件（turn/start）——
    //    插件的监听器应当收到（宿主自己也不持有实现：插件接替事件服务后，这里发的就归插件派发）
    let events = unsafe { service::get::<dyn EventService>() }.expect("事件服务已注册");
    let mut event = TurnStart::new(1);

    let emit_report = events.emit(&mut event);

    println!(
        "[宿主] {} 已派发：监听器 {} 个，被取消 {}",
        TurnStart::KIND,
        emit_report.listeners,
        emit_report.cancelled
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
}

/// 停用守卫：`enable` 之后不管从哪条路离开，`disable` 都会被调用一次。
struct DisableOnDrop<'a>(&'a LoadedPlugin);

/// 本地后端守卫：进程退出前关停所有托管的 `llama-server`。
///
/// 不能靠 `Drop` 兜在模型上：目录只存 `&'static`，`Box::leak` 的模型永不析构。
struct LocalBackendGuard;

impl Drop for LocalBackendGuard {
    fn drop(&mut self) {
        provider::llama::shutdown_all();
    }
}

impl Drop for DisableOnDrop<'_> {
    fn drop(&mut self) {
        report("停用", self.0.disable());
    }
}

/// 准备数据目录：创建 `~/.harness`，并保证清单与配置可用（首次生成，之后读回）。
///
/// 返回读到的配置 —— 根目录在这里内部消费掉，装配用不到它。
/// 失败不 panic：数据目录不可用时明确报错并退出，不带病往下跑。
fn prepare_home() -> Result<AppConfig, String> {
    let root = paths::ensure().map_err(|error| format!("数据目录不可用：{error}"))?;
    let manifest = manifest::ensure(&root).map_err(|error| format!("清单文件不可用：{error}"))?;

    println!("[宿主] 数据目录：{}", root.display());
    println!(
        "[宿主] 数据清单：{}（v{}，创建于 {} 秒）",
        manifest::path_at(&root).display(),
        manifest.version,
        manifest.created_at
    );

    // 与清单同一手法：不存在就生成模板，已存在就校验读回（读不懂则报错，不覆盖）
    let config_path = config::path_at(&root);
    let app = config::ensure(&root).map_err(|error| format!("模型配置不可用：{error}"))?;

    println!("[宿主] 模型配置：{}", config_path.display());

    Ok(app)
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
