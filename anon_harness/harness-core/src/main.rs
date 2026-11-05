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

use std::path::PathBuf;
use std::sync::{Arc, LazyLock};

use harness_api::LIFECYCLE_OK;
use harness_api::event::EventService;
use harness_api::event::agent::TurnStart;
use harness_api::model::protocol::{Answer, Question};
use harness_api::model::{KEY_DECISION, KEY_LLM, ModelRef, ModelService, ModelStatus};
use harness_api::plugin::PluginContext;
use harness_api::provider::ProviderRegistry;
use harness_api::sandbox::exec::SandboxRunner;
use harness_api::sandbox::fs::FileSystem;
use harness_api::service::ServiceInterface;
use crate::event::DefaultEventService;
use crate::model::DefaultModelService;
use self::config::Config;
use self::config::files as config_files;
use self::plugin::LoadedPlugin;
use self::provider::PROVIDER_REGISTRY;

/// 未指定启动方式时用哪个代理。
const DEFAULT_PROXY: &str = "tui";

/// 装配失败的原因：都是人话，直接进日志。
type Startup = Result<(), String>;

/// 装配好的模型目录。宿主管它叫"目录"而不是"某个后端"，换后端不改调用方。
type Models = &'static dyn ModelService;

fn main() {
    logging::init();

    if let Err(message) = run() {
        log::error!(target: "host", "{message}");
    }
}

/// 跑完整条启动链路，阻塞到启动代理结束（TUI 到用户退出）。
fn run() -> Startup {
    // 回收守卫：模型是 `Box::leak` 的、目录只存 `&'static`，`Drop` 不会跑 —— 必须显式关停
    let _shutdown = ShutdownGuard;

    let config = open_config()?;

    install_sandbox(&config)?;
    register_builtins()?;

    // 停用守卫：启用之后无论从哪条路离开，`disable` 都会按逆序跑一次
    let _disable = DisableAllOnDrop(enable_plugins());

    report_exec_backend();
    let models = assemble_models(&config)?;

    report_tables();
    report_models(models);
    ping_events()?;

    start_proxy()
}

// ── 装配阶段：按顺序推进，每个函数只做一件事 ────────────────

/// 配置与日志文件：数据目录 → 配置 → 模板 → 版本闸门 → 形状校验（一次报全）。
fn open_config() -> Result<Config, String> {
    let config = Config::open().map_err(|error| format!("配置不可用：{error}"))?;

    // 日志文件去处：路径由布局声明，写入由日志系统自己管（与配置系统分开）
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

    Ok(config)
}

/// 沙箱：策略解析 → 文件中间层装配置 → 执行器初始化 → 注册执行能力。
fn install_sandbox(config: &Config) -> Startup {
    let resolver = sandbox::PolicyResolver::from_config(config.sandbox(), config.files())
        .map_err(|error| format!("沙箱配置不可用：{error}"))?;

    let audit_log = config
        .files()
        .path(&config_files::AUDIT_LOG)
        .map_err(|error| format!("审计日志路径不可用：{error}"))?;

    let mut hub = sandbox::fs::HubConfig::new(resolver.default_policy())
        .with_read_deny(resolver.read_deny().to_vec());

    if resolver.audit_enabled() {
        hub = hub
            .with_audit(&audit_log)
            .map_err(|error| format!("沙箱审计不可用（{}）：{error}", audit_log.display()))?;
    }

    if !sandbox::fs::DEFAULT_HUB.configure(hub) {
        return Err("文件中间层配置失败（已经配置过）".to_string());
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

    // 程序执行：主流平台内置开箱即用，插件可注册同名身份接替
    // （给非主流 OS / 容器 / 远程执行器留的口子，而不是"没有插件就没有沙箱"）
    let settings = sandbox::exec::ExecutionSettings::from_config(config.exec());

    if !sandbox::exec::init(settings) {
        return Err("执行沙箱初始化失败（已经初始化过）".to_string());
    }

    let runner = sandbox::exec::get().ok_or("执行沙箱初始化失败（没有执行器）")?;

    require::<dyn SandboxRunner>(runner, "执行沙箱")
}

/// 宿主内置件：五个服务默认件 + 内置启动代理。插件注册同名身份即接替。
fn register_builtins() -> Startup {
    proxy::register(&proxy::tui::TUI);

    log::info!(target: "host", "内置启动代理：{:?}", proxy::names());

    // 模型目录的扩展点是"往目录里加模型"，而不是顶替目录本身
    static EVENT_SERVICE: LazyLock<DefaultEventService> = LazyLock::new(DefaultEventService::new);
    static MODEL_SERVICE: LazyLock<DefaultModelService> = LazyLock::new(DefaultModelService::new);

    require::<dyn EventService>(&*EVENT_SERVICE, "事件服务")?;
    require::<dyn ModelService>(&*MODEL_SERVICE, "模型目录")?;
    require::<dyn ProviderRegistry>(&*PROVIDER_REGISTRY, "提供商注册表")?;
    require::<dyn FileSystem>(&sandbox::fs::DEFAULT_HUB, "文件中间层")
}

/// 插件上下文由入口构造、按需传递：日志器 + 服务管理器 + 代理管理器。
fn enable_plugins() -> Vec<LoadedPlugin> {
    let context = PluginContext::new(
        Arc::new(logging::PluginLogger),
        Arc::new(service::HostServiceManager),
        Arc::new(proxy::HostProxyManager),
    );

    load_plugins(&context)
}

/// 程序执行后端自报能力（探测结果在插件生命周期内缓存，如实报告 `Full` / `Partial`）。
fn report_exec_backend() {
    let Some(runner) = resolve::<dyn SandboxRunner>("执行沙箱").ok() else {
        log::warn!(target: "host", "沙箱后端：无（程序执行将 fail-closed，不会无隔离透传）");
        return;
    };

    let capability = runner.capability();
    let note = if capability.note.is_empty() {
        String::new()
    } else {
        format!("：{}", capability.note)
    };

    log::info!(
        target: "host",
        "沙箱后端：{}（{}）{note}",
        capability.backend,
        capability.enforcement
    );
}

/// 模型装配：配置条目 → 提供商 `load` → 目录登记；配置没写生成槽位时才看环境变量。
fn assemble_models(config: &Config) -> Result<Models, String> {
    let models = resolve::<dyn ModelService>("模型目录")?;

    if config.models().0.is_empty() {
        log::info!(target: "host", "模型装配：配置无条目，全部走默认件");
    } else {
        for report in provider::assemble(config.models(), models) {
            log::info!(target: "host", "模型装配：{}", report.label());
        }
    }

    // 显式配置胜过环境默认
    if !config.models().0.contains_key("llm")
        && let Some(llm) = provider::from_env()
    {
        models.register(KEY_LLM, ModelRef::Llm(llm));
        log::info!(target: "host", "生成后端：按环境变量接入（{}）", llm.label());
    }

    // 统一预热：托管型本地后端异步拉起，冷启动不占首个请求
    models.prewarm();

    Ok(models)
}

/// 两张表各自独立：service 表（插件之间取用）与 proxy 表（宿主启动用）。
fn report_tables() {
    log::info!(target: "host", "已注册服务：{:?}", service::names());
    log::info!(target: "host", "可用启动代理：{:?}", proxy::names());
    log::info!(
        target: "host",
        "已知提供商：{:?}",
        PROVIDER_REGISTRY.kinds()
    );
}

/// 模型目录：谁在位、生成后端是否联网 —— 装配可能来自配置、环境变量或默认件。
fn report_models(models: Models) {
    let status = models
        .status()
        .iter()
        .map(ModelStatus::label)
        .collect::<Vec<_>>()
        .join("　");

    log::info!(target: "host", "模型目录：{status}");

    if let Some(ModelRef::Llm(model)) = models.get(KEY_LLM) {
        log::info!(
            target: "host",
            "生成后端：{}（联网 {}）",
            model.label(),
            model.is_live()
        );
    }
}

/// 事件贯通：宿主经服务表取事件服务发一个 `turn/start`（插件接替后由插件派发）。
fn ping_events() -> Startup {
    let events = resolve::<dyn EventService>("事件服务")?;
    let mut event = TurnStart::new(1);
    let report = events.emit(&mut event);

    log::info!(
        target: "host",
        "{} 已派发：监听器 {} 个，被取消 {}",
        TurnStart::KIND,
        report.listeners,
        report.cancelled
    );

    Ok(())
}

/// 插件全部就绪之后，再启动具体的启动代理（命令行参数，缺省 `tui`）。
fn start_proxy() -> Startup {
    let kind = std::env::args()
        .nth(1)
        .unwrap_or_else(|| DEFAULT_PROXY.to_string());

    let Some(proxy) = proxy::get(&kind) else {
        return Err(format!(
            "没有名为 {kind} 的启动代理；可用：{:?}",
            proxy::names()
        ));
    };

    log::info!(target: "host", "启动代理：{kind}");
    proxy.start();

    Ok(())
}

// ── 守卫：收尾必须在任何离开路径上执行 ──────────────────────

/// 退出守卫：进程退出前关停托管后端与沙箱子进程。
/// 不能靠模型 `Drop`：目录只存 `&'static`，`Box::leak` 的模型永不析构。
struct ShutdownGuard;

/// 停用守卫：启用之后不管从哪条路离开，`disable` 都会按逆序调用一次。
///
/// 它**拥有**插件句柄：`LoadedPlugin` 里的 `Library` 必须活到 `disable` 之后才卸载。
struct DisableAllOnDrop(Vec<LoadedPlugin>);

impl Drop for ShutdownGuard {
    fn drop(&mut self) {
        provider::llama::shutdown_all();
        sandbox::exec::shutdown();
    }
}

impl Drop for DisableAllOnDrop {
    fn drop(&mut self) {
        for plugin in self.0.iter().rev() {
            report("停用", plugin.disable());
        }
    }
}

// ── 辅助 ────────────────────────────────────────────────────

/// 注册一个默认件；被拒就报出来（服务表不可用，或同名已有更高优先级）。
fn require<I: ?Sized + ServiceInterface>(service: &'static I, name: &str) -> Startup {
    if service::register::<I>(service) {
        return Ok(());
    }

    Err(format!("{name}注册失败（服务表不可用或已有更高优先级）"))
}

/// 经服务表取一个能力（装配完就不再持有具体实现）。
///
/// # Safety
///
/// 调用方必须保证 `I` 与注册时使用的接口类型一致 —— 这是 `service::get` 的类型擦除契约。
/// 本文件内的调用都是同一批来自 `harness-api` 的接口，不存在混用。
fn resolve<I: ?Sized + ServiceInterface>(name: &str) -> Result<&'static I, String> {
    let service: Option<&'static I> = unsafe { service::get::<I>() };

    service.ok_or_else(|| format!("{name}不可用（服务表里没有）"))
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

    for path in vec![plugin_artifact("harness_example_plugin")] {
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
