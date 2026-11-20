mod agent;
pub mod config;
pub mod event;
mod logging;
pub mod model;
mod pack;
mod plugin;
mod prompt;
pub mod provider;
mod proxy;
pub mod sandbox;
mod service;
mod tool;

use std::path::PathBuf;
use std::sync::{Arc, LazyLock};

use crate::event::DefaultEventService;
use crate::model::DefaultModelService;
use harness_api::LIFECYCLE_OK;
use harness_api::event::EventService;
use harness_api::model::{KEY_LLM, ModelRef, ModelService};
use harness_api::pack::PackService;
use harness_api::plugin::PluginContext;
use harness_api::prompt::PromptService;
use harness_api::provider::{Provider, ProviderService};
use harness_api::proxy::{Proxy, ProxyService};
use harness_api::sandbox::exec::SandboxRunner;
use harness_api::sandbox::fs::FileSystem;
use harness_api::service::ServiceInterface;
use harness_api::tool::{Tool, ToolService};

use self::config::Config;
use self::config::files as config_files;
use self::config::seed_prompts as prompt_seeds;
use self::plugin::LoadedPlugin;

/// 宿主自己的注册来源名：内置件统一用它标注（与 `harness:` 命名空间一致）。
const HOST_NAMESPACE: &str = "harness";

type Startup = Result<(), String>;

fn main() {
    logging::init();

    if let Err(message) = run() {
        log::error!(target: "host", "{message}");
    }
}

fn run() -> Startup {
    let config = open_config()?;

    install_sandbox(&config)?;
    // 默认提示词种子必须在包加载之前：首次启动就要能被 `harness:pack` 读到
    install_prompt_seeds(&config)?;
    register_builtins(&config)?;

    // 插件库必须活到 run() 结束，否则函数表指向已卸载的代码
    let _plugins = load_plugins();
    assemble_models(&config)?;
    start_proxy()
}

fn open_config() -> Result<Config, String> {
    let config = Config::open().map_err(|error| format!("配置不可用：{error}"))?;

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

/// 安装默认提示词种子，并报告哪些目录是这次新建的。
fn install_prompt_seeds(config: &Config) -> Startup {
    let reports =
        prompt_seeds(config.files()).map_err(|error| format!("默认提示词不可用：{error}"))?;

    for report in &reports {
        if report.written.is_empty() {
            log::info!(target: "prompt", "提示词目录：{}（已存在，不做处理）", report.dir);
            continue;
        }

        log::info!(
            target: "prompt",
            "提示词目录：{}（新建，写入 {}）",
            report.dir,
            report.written.join("、"),
        );
    }

    Ok(())
}

fn register_builtins(config: &Config) -> Startup {
    // 启动代理：容器先入服务表，再登记内置方式
    require::<dyn ProxyService>(&*proxy::SERVICE, "启动代理")?;
    proxy::service()?.register(&proxy::tui::Tui, HOST_NAMESPACE);

    log::info!(target: "host", "内置启动代理：{}", proxy::tui::Tui.name());

    // 模型目录的扩展点是"往目录里加模型"，而不是顶替目录本身
    static EVENT_SERVICE: LazyLock<DefaultEventService> = LazyLock::new(DefaultEventService::new);
    static MODEL_SERVICE: LazyLock<DefaultModelService> = LazyLock::new(DefaultModelService::new);

    require::<dyn EventService>(&*EVENT_SERVICE, "事件服务")?;
    require::<dyn ModelService>(&*MODEL_SERVICE, "模型目录")?;
    require::<dyn FileSystem>(&sandbox::fs::DEFAULT_HUB, "文件中间层")?;

    // 提供商容器：容器先入服务表，再登记内置提供商（插件可登记同名 kind 接替）
    require::<dyn ProviderService>(&*provider::SERVICE, "提供商容器")?;

    let providers = provider::service()?;

    for preset in harness_api::chat::presets::PRESETS {
        if !providers.register(*preset, HOST_NAMESPACE) {
            log::warn!(target: "host", "内置提供商登记被拒：{}", preset.kind);
        }
    }

    if !providers.register(&provider::llama::PROVIDER, HOST_NAMESPACE) {
        log::warn!(target: "host", "内置提供商登记被拒：llama");
    }

    // Anthropic 兼容 Messages 协议族：与 OpenAI 兼容预设并列的第二条协议（DeepSeek `/anthropic`）
    if !providers.register(&provider::messages::PROVIDER, HOST_NAMESPACE) {
        log::warn!(target: "host", "内置提供商登记被拒：{}", provider::messages::KIND);
    }

    // 本地进程内模型：三类能力各一个提供商（权重目录由 config.json 的 models 段给出）
    for (provider, kind) in [
        (&harness_local::BGE_PROVIDER as &'static dyn Provider, "bge"),
        (&harness_local::LAYA_PROVIDER, "laya"),
        (&harness_local::QWEN3_PROVIDER, "qwen3-local"),
    ] {
        if !providers.register(provider, HOST_NAMESPACE) {
            log::warn!(target: "host", "内置提供商登记被拒：{kind}");
        }
    }

    log::info!(target: "host", "内置提供商：{}", providers.kinds().join("、"));

    // 包目录：容器先入服务表，再加载数据目录里的 character / skill / agent 包
    // （插件可以在 on_enable 里登记同名包接替）
    require::<dyn PackService>(&*pack::SERVICE, "包目录")?;

    let packs = pack::service()?;
    let report = pack::loader::load(packs, config.files());

    log::info!(
        target: "host",
        "包目录：{}（加载 {}，失败 {}）",
        pack::label(packs),
        report.loaded,
        report.failed,
    );

    // 系统提示：容器先入服务表，再写入 agent 选择
    // （宿主纪律段不经过容器，插件在 on_enable 里追加自己的段，但覆盖不了保留名）
    require::<dyn PromptService>(&*prompt::SERVICE, "系统提示")?;

    let prompts = prompt::service()?;

    // 配置优先，环境变量兜底；都没有时渲染阶段缺省用 agents/default.md
    let agent = config
        .prompt()
        .agent
        .clone()
        .or_else(|| std::env::var(prompt::ENV_AGENT).ok());

    prompts.set_agent(agent.as_deref());

    log::info!(
        target: "host",
        "系统提示：段容器已就绪（宿主保留名 {}；插件段在 on_enable 里追加）",
        harness_api::prompt::RESERVED.join("、"),
    );

    // 工具表：容器先入服务表，再登记宿主自带的工具（插件可登记同名工具接替）
    require::<dyn ToolService>(&*tool::SERVICE, "工具注册表")?;

    let tools = tool::service()?;
    let builtins: [&'static dyn Tool; 8] = [
        &tool::builtin::read_file::TOOL,
        &tool::builtin::write_file::TOOL,
        &tool::builtin::edit_file::TOOL,
        &tool::builtin::use_pack::TOOL,
        &tool::builtin::page_render::TOOL,
        &tool::builtin::run_command::TOOL,
        &tool::builtin::read_image::TOOL,
        &tool::builtin::ask_user::TOOL,
    ];

    for builtin in builtins {
        if !tools.register(builtin, HOST_NAMESPACE) {
            log::warn!(target: "host", "内置工具登记被拒：{}", builtin.name());
        }
    }

    log::info!(target: "host", "内置工具：{}", tool::names_label());

    Ok(())
}

fn assemble_models(config: &Config) -> Startup {
    // 类型擦除契约：这里的接口类型与注册时一致
    let models =
        unsafe { service::get::<dyn ModelService>() }.ok_or("模型目录不可用（服务表里没有）")?;

    // 提供商容器同样从服务表取：插件若接替了容器，装配看到的就是同一个实例
    let providers = provider::service()?;

    if config.models().0.is_empty() {
        log::info!(target: "host", "模型装配：配置无条目，全部走默认件");
    } else {
        for report in provider::assemble(providers, config.models(), models) {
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

    models.prewarm();

    Ok(())
}

fn start_proxy() -> Startup {
    let kind = std::env::args().nth(1).unwrap_or_else(|| "tui".to_string());

    let Some(proxy) = proxy::service()?.get(&kind) else {
        return Err(format!("没有名为 {kind} 的启动代理"));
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

/// 加载示例插件：失败只告警，不影响后续启动。
fn load_plugins() -> Vec<LoadedPlugin> {
    let context = PluginContext::new(
        Arc::new(logging::PluginLogger),
        Arc::new(service::HostServiceManager),
    );

    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .join("target/debug")
        .join(format!(
            "{}harness_example_plugin{}",
            std::env::consts::DLL_PREFIX,
            std::env::consts::DLL_SUFFIX
        ));

    let plugin = match LoadedPlugin::load(&path) {
        Ok(plugin) => plugin,
        Err(error) => {
            log::warn!(target: "host", "插件跳过（{}）：{error}", path.display());
            return Vec::new();
        }
    };

    log::info!(target: "host", "已加载插件：{}", plugin.info().name);

    let load_code = plugin.on_load(&context);
    let enable_code = plugin.enable();

    if load_code != LIFECYCLE_OK || enable_code != LIFECYCLE_OK {
        log::warn!(
            target: "host",
            "插件 {} 生命周期返回异常（{load_code}/{enable_code}）",
            plugin.info().name
        );
    }

    vec![plugin]
}
