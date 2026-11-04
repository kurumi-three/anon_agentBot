//! 宿主入口：演示插件从加载到停用的完整链路。
//!
//! 链路：**准备数据目录**（`~/.harness` + 配置）→ 注册内置启动代理、事件服务与模型目录 →
//! 加载（取函数表；on_load 时把上下文交给插件）→ 读元数据 → 启用（插件注册服务，也可以接替/新增启动代理）→
//! 查看可用启动方式 → **启动代理**（当前内置只有 `tui`）→ 停用。
//!
//! 日志：所有输出都走 [`logging`]（`log` 门面 + 宿主自己的 sink），没有裸 `println!`。

mod agent;
pub mod config;
pub mod context;
pub mod event;
mod logging;
pub mod model;
mod plugin;
pub mod provider;
mod proxy;
pub mod sandbox;
mod service;

use self::config::Config;
use self::config::files as config_files;
use self::plugin::LoadedPlugin;
use self::sandbox::PolicyResolver;
use harness_api::LIFECYCLE_OK;
use harness_api::event::EventService;
use harness_api::event::agent::TurnStart;
use harness_api::model::protocol::{Answer, Question};
use harness_api::model::{KEY_DECISION, KEY_LLM, ModelRef, ModelService, ModelStatus};
use harness_api::plugin::PluginContext;
use harness_api::provider::ProviderRegistry;
use harness_api::sandbox::exec::SandboxRunner;
use harness_api::sandbox::fs::FileSystem;
use std::path::PathBuf;
use std::sync::Arc;

/// 未指定启动方式时用哪个代理。
const DEFAULT_PROXY: &str = "tui";

fn main() {
    // 日志先装：配置加载失败也要能记下来；控制台只是"进 TUI 之前"的去处
    logging::init();

    // 托管后端与沙箱子进程都必须显式回收：模型是 `Box::leak` 的，`Drop` 不会跑
    let _local_backends = LocalBackendGuard;

    // 0. 数据目录与配置：一次打开 —— 定位 → 创建 → 配置 → 校验
    let config = match Config::open() {
        Ok(config) => config,
        Err(error) => {
            log::error!(target: "host", "{error}");
            return;
        }
    };

    // 0.0 日志文件：路径由布局声明，写入由日志系统自己做（与配置系统分开）
    match config.files().path(&config_files::HARNESS_LOG) {
        Ok(path) => {
            if let Err(error) = logging::attach_file(&path) {
                log::warn!(target: "host", "日志文件不可用（{}）：{error}", path.display());
            }
        }
        Err(error) => log::warn!(target: "host", "日志路径不可用：{error}"),
    }

    log::info!(target: "host", "数据目录：{}", config.files().root().display());
    log::info!(target: "host", "配置：{}", config.path().display());

    // 0.1 沙箱策略：只接自己那段配置；解析失败就不启动，配置写错时不能带病跑
    let resolver = match PolicyResolver::from_config(config.sandbox(), config.files()) {
        Ok(resolver) => resolver,
        Err(error) => {
            log::error!(target: "host", "沙箱配置不可用：{error}");
            return;
        }
    };

    // 0.2 文件中间层：注册前先装配置（默认策略 / 读拒绝名单 / 审计）
    let Ok(audit_log) = config.files().path(&config_files::AUDIT_LOG) else {
        log::error!(target: "host", "审计日志路径不可用");
        return;
    };

    let hub_config = sandbox::fs::HubConfig::new(resolver.default_policy())
        .with_read_deny(resolver.read_deny().to_vec());

    let hub_config = if resolver.audit_enabled() {
        match hub_config.with_audit(&audit_log) {
            Ok(config) => config,
            Err(error) => {
                log::error!(
                    target: "host",
                    "沙箱审计不可用（{}）：{error}",
                    audit_log.display()
                );
                return;
            }
        }
    } else {
        hub_config
    };

    if !sandbox::fs::DEFAULT_HUB.configure(hub_config) {
        log::error!(target: "host", "文件中间层配置失败（已经配置过）");
        return;
    }

    log::info!(
        target: "host",
        "沙箱：文件围栏 {}（工作区 {}）",
        resolver.mode(),
        resolver.workspace_root().display()
    );

    if resolver.audit_enabled() {
        log::info!(target: "host", "沙箱审计：{}（开启）", audit_log.display());
    }

    // 1. 注册宿主内置件（只是默认实现，插件注册同名身份即接替）；
    //    宿主自己也一律经服务表取用，避免接替后两边看到两份不同的表
    proxy::register(&proxy::tui::TUI);
    log::info!(target: "host", "内置启动代理：{:?}", proxy::names());

    if !service::register::<dyn EventService>(&*event::DEFAULT_SERVICE) {
        log::error!(target: "host", "事件服务注册失败（服务表不可用）");
        return;
    }

    // 模型目录的扩展点是"往目录里加模型"，而不是顶替目录本身
    if !service::register::<dyn ModelService>(&*model::DEFAULT_SERVICE) {
        log::error!(target: "host", "模型目录注册失败（服务表不可用）");
        return;
    }

    // 提供商注册表：插件可自带一种后端，由宿主按配置（kind）调用它去装载
    if !service::register::<dyn ProviderRegistry>(&*provider::PROVIDER_REGISTRY) {
        log::error!(target: "host", "提供商注册表注册失败（服务表不可用）");
        return;
    }

    // 文件操作唯一出入口：工具层与插件都经它取用，不直接碰 std::fs
    if !service::register::<dyn FileSystem>(&sandbox::fs::DEFAULT_HUB) {
        log::error!(target: "host", "文件中间层注册失败（服务表不可用）");
        return;
    }

    // 程序执行：主流平台由宿主内置开箱即用，插件可注册同名服务接替
    // （给非主流 OS / 容器 / 远程执行器留的口子，而不是"没有插件就没有沙箱"）
    let exec_settings = sandbox::exec::ExecutionSettings::from_config(config.exec());

    if !sandbox::exec::init(exec_settings) {
        log::error!(target: "host", "执行沙箱初始化失败（已经初始化过）");
        return;
    }

    let Some(runner) = sandbox::exec::get() else {
        log::error!(target: "host", "执行沙箱初始化失败（没有执行器）");
        return;
    };

    if !service::register::<dyn SandboxRunner>(runner) {
        log::error!(target: "host", "执行沙箱注册失败（服务表不可用）");
        return;
    }

    let models = unsafe { service::get::<dyn ModelService>() }.expect("模型目录已注册");

    // 2. 加载插件：顺序固定、逐插件容错（插件是扩展，不是基础能力的前提）。
    //    上下文由入口构造、按需传递：日志器 + 服务管理器 + 代理管理器。
    let plugin_context = PluginContext::new(
        Arc::new(logging::PluginLogger),
        Arc::new(service::HostServiceManager),
        Arc::new(proxy::HostProxyManager),
    );
    let loaded = load_plugins(&plugin_context);

    // 启用之后无论从哪条路离开，停用都会执行（上下文已由插件在 on_load 里保存）
    let _disable = DisableAllOnDrop(&loaded);

    // 程序执行后端：插件自报能力（探测结果在插件生命周期内缓存）
    match unsafe { service::get::<dyn SandboxRunner>() } {
        Some(runner) => {
            let capability = runner.capability();

            log::info!(
                target: "host",
                "沙箱后端：{}（{}）{}",
                capability.backend,
                capability.enforcement,
                if capability.note.is_empty() {
                    String::new()
                } else {
                    format!("：{}", capability.note)
                }
            );
        }
        None => {
            log::warn!(target: "host", "沙箱后端：无（程序执行将 fail-closed，不会无隔离透传）")
        }
    }

    // 装配期：在插件之后按配置装内置后端（显式配置胜过插件自带的桩）；
    // 同槽位有第二个提供者时，装配器会在报告里点名
    if config.models().0.is_empty() {
        log::info!(target: "host", "模型装配：配置无条目，全部走默认件");
    } else {
        for report in provider::assemble(config.models(), models) {
            log::info!(target: "host", "模型装配：{}", report.label());
        }
    }

    // 配置没写生成后端时才看环境变量（显式配置胜过环境默认）
    if !config.models().0.contains_key("llm")
        && let Some(llm) = provider::from_env()
    {
        models.register(KEY_LLM, ModelRef::Llm(llm));
        log::info!(target: "host", "生成后端：按环境变量接入（{}）", llm.label());
    }

    // 统一预热：托管型本地后端异步拉起，冷启动不占首个请求
    models.prewarm();

    // 4. 两张表各自独立：service 表（插件之间取用）与 proxy 表（宿主启动用）
    log::info!(target: "host", "已注册服务：{:?}", service::names());
    log::info!(target: "host", "可用启动代理：{:?}", proxy::names());
    log::info!(
        target: "host",
        "已知提供商：{:?}",
        provider::PROVIDER_REGISTRY.kinds()
    );

    // 模型目录：宿主同样经服务表取，不持有 DefaultModelService
    log::info!(
        target: "host",
        "模型目录：{}",
        models
            .status()
            .iter()
            .map(ModelStatus::label)
            .collect::<Vec<_>>()
            .join("　")
    );

    // 生成后端是谁在位：装配可能来自配置、环境变量或目录默认件，说清楚才好排查
    if let Some(ModelRef::Llm(model)) = models.get(KEY_LLM) {
        log::info!(
            target: "host",
            "生成后端：{}（联网 {}）",
            model.label(),
            model.is_live()
        );
    }

    // 跨 dylib 探针：宿主调用插件登记的模型，返回的 Answers 里有 String。
    // 这一行跑通才说明契约类型真的跨得过边界（插件分配、宿主释放）。
    let ModelRef::Decision(decision) = models.get(KEY_DECISION).expect("canonical 判别 key 恒在")
    else {
        log::error!(target: "host", "harness:decision 不是判别模型");
        return;
    };

    match decision.decide("宿主侧探针", &[Question::noul("probe", "示例探针")]) {
        Some(answers) => log::info!(
            target: "host",
            "判别模型往返：{} 条作答，置信度 {:?}",
            answers.len(),
            answers.get("probe").map(Answer::confidence)
        ),
        None => log::info!(target: "host", "判别模型未接入（走降级路径）"),
    }

    // 5. 事件贯通：宿主经服务表取事件服务发一个 turn/start（插件接替后由插件派发）
    let events = unsafe { service::get::<dyn EventService>() }.expect("事件服务已注册");
    let mut event = TurnStart::new(1);

    let emit_report = events.emit(&mut event);

    log::info!(
        target: "host",
        "{} 已派发：监听器 {} 个，被取消 {}",
        TurnStart::KIND,
        emit_report.listeners,
        emit_report.cancelled
    );

    // 6. 插件全部就绪之后，再启动具体的启动代理（命令行参数，默认 tui）
    let kind = std::env::args()
        .nth(1)
        .unwrap_or_else(|| DEFAULT_PROXY.to_string());

    let Some(proxy) = proxy::get(&kind) else {
        log::error!(target: "host", "没有名为 {kind} 的启动代理；可用：{:?}", proxy::names());
        return;
    };

    log::info!(target: "host", "启动代理：{kind}");
    proxy.start();
}

/// 停用守卫：启用之后不管从哪条路离开，`disable` 都会按逆序调用一次。
struct DisableAllOnDrop<'a>(&'a [LoadedPlugin]);

/// 退出守卫：进程退出前关停托管后端与沙箱子进程。
/// 不能靠模型 `Drop`：目录只存 `&'static`，`Box::leak` 的模型永不析构。
struct LocalBackendGuard;

impl Drop for LocalBackendGuard {
    fn drop(&mut self) {
        provider::llama::shutdown_all();
        sandbox::exec::shutdown();
    }
}

impl Drop for DisableAllOnDrop<'_> {
    fn drop(&mut self) {
        for plugin in self.0.iter().rev() {
            report("停用", plugin.disable());
        }
    }
}

/// 把生命周期结果码翻成人话（插件侧已把 panic 兜成结果码）。
fn report(action: &str, code: i32) {
    if code == LIFECYCLE_OK {
        log::info!(target: "host", "{action}成功");
        return;
    }

    log::warn!(target: "host", "{action}失败：插件内部 panic 已被隔离（码 {code}）");
}

/// 加载固定列表里的插件：顺序固定、逐插件容错（一个失败只打一行，继续下一个）。
fn load_plugins(context: &PluginContext) -> Vec<LoadedPlugin> {
    let mut loaded = Vec::new();

    for path in plugin_paths() {
        let plugin = match LoadedPlugin::load(&path) {
            Ok(plugin) => plugin,
            Err(error) => {
                log::warn!(target: "host", "插件跳过（{}）：{error}", path.display());
                continue;
            }
        };

        let info = plugin.info();
        log::info!(
            target: "host",
            "已加载插件：{}（{}）",
            info.name,
            plugin.path().display()
        );
        log::info!(
            target: "host",
            "        硬依赖：{:?}　软依赖：{:?}",
            info.depends,
            info.soft_depends
        );

        report("加载", plugin.on_load(context));
        report("启用", plugin.enable());

        loaded.push(plugin);
    }

    loaded
}

/// 插件产物：target/debug/libharness_example_plugin.so（Windows 上是 .dll）。首版只加载示例插件。
fn plugin_paths() -> Vec<PathBuf> {
    vec![plugin_artifact("harness_example_plugin")]
}

fn plugin_artifact(crate_name: &str) -> PathBuf {
    let name = format!(
        "{}harness_{}{}",
        std::env::consts::DLL_PREFIX,
        crate_name.trim_start_matches("harness_"),
        std::env::consts::DLL_SUFFIX
    );

    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .join("target/debug")
        .join(name)
}
