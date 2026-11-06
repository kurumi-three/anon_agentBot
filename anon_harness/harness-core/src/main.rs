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
use harness_api::model::{KEY_LLM, ModelRef, ModelService};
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

fn main() {
    logging::init();

    if let Err(message) = run() {
        log::error!(target: "host", "{message}");
    }
}

/// 启动链路：配置 → 沙箱 → 内置件 → 插件 → 模型 → 代理。
fn run() -> Startup {
    let config = open_config()?;

    install_sandbox(&config)?;
    register_builtins()?;

    let _plugins = enable_plugins();
    assemble_models(&config)?;
    start_proxy()
}

/// 配置与日志文件：数据目录 → 配置 → 模板 → 版本闸门 → 形状校验。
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

/// 沙箱：策略 → 文件中间层 → 执行器。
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

    // 程序执行：主流平台内置开箱即用，插件可注册同名身份接替
    let settings = sandbox::exec::ExecutionSettings::from_config(config.exec());

    if !sandbox::exec::init(settings) {
        return Err("执行沙箱初始化失败（已经初始化过）".to_string());
    }

    let runner = sandbox::exec::get().ok_or("执行沙箱初始化失败（没有执行器）")?;

    require::<dyn SandboxRunner>(runner, "执行沙箱")?;

    log::info!(
        target: "host",
        "沙箱：文件围栏 {}（工作区 {}）",
        resolver.mode(),
        resolver.workspace_root().display()
    );

    Ok(())
}

/// 内置件：服务默认件 + 内置启动代理，插件注册同名身份即接替。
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

/// 模型装配：配置条目 → 提供商 `load` → 目录登记；配置没写生成槽位时才看环境变量。
fn assemble_models(config: &Config) -> Startup {
    // 类型擦除契约：这里的接口类型与注册时一致
    let models = unsafe { service::get::<dyn ModelService>() }
        .ok_or("模型目录不可用（服务表里没有）")?;

    if config.models().0.is_empty() {
        log::info!(target: "host", "模型装配：配置无条目，全部走默认件");
    } else {
        for report in provider::assemble(config.models(), models) {
            log::info!(target: "host", "模型装配：{}", report.label());
        }
    }

    // 显式配置胜过环境默认
    if !config.models().0.contains_key("llm") && let Some(llm) = provider::from_env() {
        models.register(KEY_LLM, ModelRef::Llm(llm));
        log::info!(target: "host", "生成后端：按环境变量接入（{}）", llm.label());
    }

    models.prewarm();

    Ok(())
}

/// 启动代理：命令行参数，缺省 `tui`。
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

/// 注册一个默认件；被拒就报错（服务表不可用，或同名已有更高优先级）。
fn require<I: ?Sized + ServiceInterface>(service: &'static I, name: &str) -> Startup {
    if service::register::<I>(service) {
        return Ok(());
    }

    Err(format!("{name}注册失败（服务表不可用或已有更高优先级）"))
}

/// 加载固定列表里的插件：顺序固定、逐插件容错。
fn load_plugins(context: &PluginContext) -> Vec<LoadedPlugin> {
    let mut loaded = Vec::new();

    for path in [plugin_artifact("harness_example_plugin")] {
        let plugin = match LoadedPlugin::load(&path) {
            Ok(plugin) => plugin,
            Err(error) => {
                log::warn!(target: "host", "插件跳过（{}）：{error}", path.display());
                continue;
            }
        };

        log::info!(target: "host", "已加载插件：{}", plugin.info().name);

        let load_code = plugin.on_load(context);
        let enable_code = plugin.enable();

        if load_code != LIFECYCLE_OK || enable_code != LIFECYCLE_OK {
            log::warn!(
                target: "host",
                "插件 {} 生命周期返回异常（{load_code}/{enable_code}）",
                plugin.info().name
            );
        }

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
