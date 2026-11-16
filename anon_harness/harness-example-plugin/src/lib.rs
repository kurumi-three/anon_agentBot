//! 示例插件：演示宿主契约的全部用法。
//!
//! - 身份只在 `PluginMeta` 里声明一次，生命周期只负责注册服务；
//! - 宿主只在 `on_load` 传入一次 [`PluginContext`]，**框架自动保存**；
//!   插件用 `self.context()` 取（等价于 Bukkit 的 `this.getLogger()`），不用声明字段；
//! - 挂事件监听器、往模型目录里加模型（接替宿主的降级件）；
//! - 往 `harness:prompt` 追加一段静态约定（宿主按槽位拼接，插件只提供正文）；
//! - 自带一个提供商（[`PluginLlmProvider`]）：不自己构造模型，交给宿主按配置调用；
//! - 插件作者不碰跨 dylib 样板 —— `export_plugin!` 一行导出。
//!
//! 给宿主加模型的两条路：实现能力 trait 后 [`ModelService::register`]（模型已在手），
//! 或实现 [`Provider`] 后登记进提供商表（装载需要 `dir` / `params`）。

use harness_api::NamespacedKey;
use harness_api::Priority;
use harness_api::context::{Message, Role};
use harness_api::event::agent::TurnStart;
use harness_api::event::{Event, EventId, EventListener, EventService};
use harness_api::model::protocol::{Answer, Answers, Question, Response};
use harness_api::model::{
    DecisionModel, Fatal, KEY_DECISION, LlmModel, Model, ModelRef, ModelService, Reply,
};
use harness_api::plugin::{LogLevel, Plugin, PluginContext, PluginMeta};
use harness_api::prompt::{PromptSection, PromptService, PromptSlot};
use harness_api::provider::{LoadError, LoadSpec, Provider, ProviderService};
use harness_api::proxy::{Proxy, ProxyService};
use harness_api::service::{self, ServiceInterface};
use harness_api::tool::Tool;

/// 插件往 system 提示里加的段：宿主按槽位拼接，插件只提供静态文本。
///
/// 与工具 / 包 / 提供商同一条路 —— 加段不碰拼接规则，也覆盖不了宿主保留名。
static PROMPT_SECTION: PromptSection = PromptSection {
    slot: PromptSlot::Extra,
    name: "hello:note",
    source: "hello",
    title: "插件约定",
    body: "示例插件加的段：本项目的改动先跑测试再交付。",
};

/// 示例服务接口：接口名挂在 [`ServiceInterface`] 上。
///
/// 真实项目里这个 trait 属于服务提供方发布的接口包；示例放在插件内只为了少一个 crate。
/// `Send + Sync` 是必需的：句柄存在全局表里，可被任意线程取用。
pub trait GreeterService: Send + Sync {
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

/// 示例判别模型：往宿主的模型目录里加一个真后端。
///
/// 它接替 `harness:decision` 上宿主预置的降级件。返回的 [`Answers`] 里带 `String`，
/// **由插件分配、由宿主释放** —— 这正是跨 dylib 所有权路径的实测点。
struct EchoDecision;

impl Model for EchoDecision {
    fn name(&self) -> &'static str {
        "hello:echo-decision"
    }

    fn ready(&self) -> bool {
        true
    }
}

impl DecisionModel for EchoDecision {
    fn decide(&self, _state: &str, questions: &[Question]) -> Option<Answers> {
        Some(
            questions
                .iter()
                .map(|question| {
                    Response::new(
                        question.id.clone(),
                        Answer::Noul {
                            noul: 1.0,
                            confidence: 1.0,
                        },
                    )
                })
                .collect(),
        )
    }
}

static ECHO_DECISION: EchoDecision = EchoDecision;

/// 插件自带的生成模型：**由宿主按配置调用插件装载出来**。
///
/// 与 [`EchoDecision`] 的区别不在能力，而在"谁构造"：这个模型的 `greeting` 来自
/// `config.json` 里写给本提供商的 `params` —— 它证明参数真的从配置走到了插件里。
struct PluginLlm {
    /// 招呼语，来自配置参数（缺省 `你好`）。
    greeting: String,
}

impl Model for PluginLlm {
    fn name(&self) -> &'static str {
        "hello:plugin-llm"
    }

    fn ready(&self) -> bool {
        true
    }
}

impl LlmModel for PluginLlm {
    fn is_live(&self) -> bool {
        // 宿主用 `is_live` 判断"有没有真后端"，false 会让状态栏提示"未配置模型"。
        // 本插件确实不联网，所以这里如实说 false —— 代价是状态栏的提示与本插件
        // 实际能成功返回回复这件事不一致。真实后端不联网时也该照实说。
        false
    }

    /// 插件没有真的 wire 格式，但转译仍是它自己的事：
    /// 请求体就是一行 `<上下文条数>\t<最后一条用户消息>`，`decode` 再读回来。
    fn encode(&self, messages: &[Message], _tools: &[&'static dyn Tool]) -> Result<String, Fatal> {
        let last_user = messages
            .iter()
            .rev()
            .find(|message| message.role == Role::User)
            .and_then(|message| message.content.clone())
            .unwrap_or_default();

        Ok(format!("{}\t{}", messages.len(), last_user))
    }

    fn decode(&self, body: &str) -> Result<Reply, String> {
        let (count, last_user) = body.split_once('\t').unwrap_or((body, ""));

        Ok(Reply {
            text: format!(
                "{}（插件后端 hello:plugin-llm，本次带 {count} 条上下文）你说的是：{last_user}",
                self.greeting
            ),
            reasoning: None,
            tool_calls: Vec::new(),
            usage: None,
            finish_reason: Some("stop".to_string()),
        })
    }

    fn complete(&self, messages: &[Message], tools: &[&'static dyn Tool]) -> Result<Reply, String> {
        let body = self
            .encode(messages, tools)
            .map_err(|fatal| fatal.to_string())?;

        self.decode(&body)
    }
}

/// 提供商自己的参数类型。
///
/// 契约层给的是 **JSON 文本**（`harness-api` 零第三方依赖，不认识 serde_json），
/// 所以解析由插件自己做 —— 这正是"契约轻、使用方各自带依赖"的形态。
#[derive(Debug, Default, serde::Deserialize)]
#[serde(rename_all = "camelCase", default)]
struct PluginParams {
    greeting: Option<String>,
}

/// 插件自带的提供商：宿主按 `config.json` 的 `kind` 找到它并调用 [`Provider::load`]。
struct PluginLlmProvider;

impl Provider for PluginLlmProvider {
    fn kind(&self) -> &'static str {
        // 带命名空间是刻意的：插件的 kind 不该与内置的 deepseek / llama 撞名。
        // 宿主侧的表 key 就是这个名字，所以插件之间也不会互相覆盖。
        "hello:plugin-llm"
    }

    fn load(&self, spec: &LoadSpec) -> Result<ModelRef, LoadError> {
        let params: PluginParams = if spec.has_params() {
            serde_json::from_str(&spec.params).map_err(|error| LoadError::Params {
                reason: error.to_string(),
            })?
        } else {
            PluginParams::default()
        };

        let model = PluginLlm {
            greeting: params.greeting.unwrap_or_else(|| "你好".to_string()),
        };

        // 与宿主内置提供商同一手法：目录只存 `&'static`，进程期模型故意泄漏
        Ok(ModelRef::Llm(Box::leak(Box::new(model))))
    }
}

static PLUGIN_LLM_PROVIDER: PluginLlmProvider = PluginLlmProvider;

/// 事件监听器：宿主发 [`TurnStart`] 时被调用。
///
/// 入参是 trait object，插件能用的只有**事件标识**与**取消位** ——
/// 具体字段读不到（downcast 依赖 `TypeId`，跨编译产物不可靠）。
///
/// **只观察，不拦截**：`TurnStart` 是可取消事件，置位后循环会把整轮按 `blocked`
/// 收尾 —— 示例插件每次都取消的话，每次对话都会被它挡掉（这正是它第一版的行为）。
/// 真正的权限 / 门禁插件才应该在 `ToolCallRequested` 上这么做。
///
/// 监听器要活到进程结束（注册要求 `&'static`），所以它**自己 clone 一份上下文**：
/// 上下文内部是 `Arc`，clone 只是引用计数 —— 不需要任何全局变量。
struct TurnListener {
    context: PluginContext,
}

impl EventListener for TurnListener {
    fn on_event(&self, event: &mut dyn Event) {
        self.context
            .log(LogLevel::Info, &format!("事件监听器：收到 {}", event.id()));

        // 取消位仍然可读：它是否存在，说明这个事件是不是可拦截点。
        // 示例不在这里置位 —— 拦截会让本轮直接 blocked，演示价值抵不上副作用。
        let cancellable = event.cancel_slot().is_some();

        self.context.log(
            LogLevel::Debug,
            &format!("事件监听器：{} 可拦截 = {cancellable}", event.id()),
        );
    }
}

/// 插件本体：unit struct，`export_plugin!` 会把它放进 `static`。
/// 示例启动代理：演示"插件也能登记启动方式"。
///
/// 宿主默认启动 `tui`，所以它不会被启动 —— 能登记成功就说明容器通道是通的。
struct PluginProxy;

impl Proxy for PluginProxy {
    fn name(&self) -> &'static str {
        "hello:ui"
    }

    fn start(&self) {}
}

static PLUGIN_PROXY: PluginProxy = PluginProxy;

struct HelloPlugin;

impl Plugin for HelloPlugin {
    const PLUGIN_META: &'static PluginMeta = &PluginMeta {
        name: "hello",
        depends: &[],
        soft_depends: &[],
    };

    /// 默认实现是空的；这里覆盖它只做加载期日志 —— 上下文在调用前已由框架保存。
    fn on_load(&self) {
        self.context().log(LogLevel::Info, "on_load：上下文已就绪");
    }

    fn on_enable(&self) {
        let context = self.context();

        // 注册就一行：泛型参数是「接口」，实现类型不进服务表
        if !service::register::<dyn GreeterService>(context, &GREETER) {
            context.log(LogLevel::Error, "on_enable：greeter 服务注册被拒");
            return;
        }

        // 按接口取回刚注册的服务，验证 register → get 往返真的通。
        // 真实场景里是另一个插件依赖同一份接口包来取。
        let text = unsafe { service::get::<dyn GreeterService>(context) }
            .map(|greeter| greeter.greet("世界"));

        context.log(
            LogLevel::Info,
            &format!("on_enable：greeter 已就绪，试调用 → {text:?}"),
        );

        // 挂一个事件监听器：宿主启动完成后会发一个 turn/start 过来。
        // 监听器自己 clone 一份上下文（内部是 Arc），不需要全局变量。
        let Some(events) = (unsafe { service::get::<dyn EventService>(context) }) else {
            context.log(
                LogLevel::Error,
                "on_enable：事件服务不可用，事件监听器未挂载",
            );
            return;
        };

        let listener: &'static dyn EventListener = Box::leak(Box::new(TurnListener {
            context: PluginContext::clone(context),
        }));

        if !events.register(EventId::of::<TurnStart>(), Priority::Normal, listener) {
            context.log(LogLevel::Error, "on_enable：事件监听器注册被拒");
            return;
        }

        context.log(LogLevel::Info, "on_enable：事件监听器已挂载（turn/start）");

        // 往模型目录里加模型：接替宿主在 harness:decision 上预置的降级件。
        // 插件只拿到目录的接口引用，不知道宿主用的是哪个实现 —— 这正是「接口即 key」。
        let Some(models) = (unsafe { service::get::<dyn ModelService>(context) }) else {
            context.log(LogLevel::Error, "on_enable：模型目录不可用，示例模型未登记");
            return;
        };

        let replaced = models.register(KEY_DECISION, ModelRef::Decision(&ECHO_DECISION));

        context.log(
            LogLevel::Info,
            &format!(
                "on_enable：示例判别模型已登记到 {KEY_DECISION}，接替 {:?}",
                replaced.map(|previous| previous.model().name())
            ),
        );

        // 自带一个提供商：登记之后，宿主会按 config.json 里的 kind 调用它去装载。
        // 注意这条路是**反过来的** —— 插件不构造模型，只提供"怎么构造"。
        let Some(providers) = (unsafe { service::get::<dyn ProviderService>(context) }) else {
            context.log(
                LogLevel::Error,
                "on_enable：提供商容器不可用，插件提供商未登记",
            );
            return;
        };

        // 与启动代理一样带上注册来源：同 kind 覆盖时宿主能打印出"谁覆盖了谁"
        let accepted = providers.register(
            &PLUGIN_LLM_PROVIDER,
            <HelloPlugin as Plugin>::PLUGIN_META.name,
        );

        context.log(
            if accepted {
                LogLevel::Info
            } else {
                LogLevel::Error
            },
            &format!(
                "on_enable：插件提供商 {} 登记{}，宿主可按配置调用它装载",
                PLUGIN_LLM_PROVIDER.kind(),
                if accepted { "成功" } else { "被拒" }
            ),
        );

        // 往系统提示里加一段：槽位由插件选，拼接与保留名归宿主
        match unsafe { service::get::<dyn PromptService>(context) } {
            Some(prompts) => {
                let accepted = prompts.register(&PROMPT_SECTION);
                context.log(
                    if accepted {
                        LogLevel::Info
                    } else {
                        LogLevel::Error
                    },
                    &format!(
                        "on_enable：提示段 {} 登记{}",
                        PROMPT_SECTION.name,
                        if accepted { "成功" } else { "被拒" }
                    ),
                );
            }
            None => context.log(LogLevel::Error, "on_enable：系统提示容器不可用"),
        }

        // 登记一种启动方式：容器本身就是服务（harness:proxy），不需要额外的上下文通道。
        // 宿主默认启动 `tui`，所以它不会被启动 —— 登记成功即可。
        match unsafe { service::get::<dyn ProxyService>(context) } {
            Some(proxies) => {
                proxies.register(&PLUGIN_PROXY, <HelloPlugin as Plugin>::PLUGIN_META.name);
                context.log(LogLevel::Info, "on_enable：启动代理 hello:ui 已登记");
            }
            None => context.log(LogLevel::Error, "on_enable：代理容器不可用"),
        }
    }

    fn on_disable(&self) {
        self.context().log(LogLevel::Info, "on_disable：插件已停用");
    }
}

// 唯一必须写的一行：导出 plugin_abi_version 与 plugin_entry，并在插件侧兜住 panic。
harness_api::export_plugin!(HelloPlugin);
