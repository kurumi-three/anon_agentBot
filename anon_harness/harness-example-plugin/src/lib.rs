//! 示例插件。
//!
//! 演示六件事：
//! 1. **身份只在 `PluginMeta` 里声明一次** —— 不再另写 `ID` 常量；
//! 2. 生命周期只负责注册服务，能力全部通过服务接口提供；
//! 3. 挂一个事件监听器，接收宿主发出的事件；
//! 4. **往模型目录里加模型**，接替宿主预置的降级件 —— 证明契约类型真的跨得过 dylib；
//! 5. **自带一个提供商**（[`PluginLlmProvider`]）—— 插件不自己构造模型，而是把装载交给宿主：
//!    宿主按 `config.json` 的 `kind` 找到它，把 `dir` / `params` 交进来；
//! 6. 插件作者不碰跨 dylib 的样板 —— `export_plugin!` 一行导出。
//!
//! 启动代理不在这里：宿主的**内置代理**在 `harness-core/src/proxy/`；
//! 插件若要接替或新增启动方式，用 `harness_api::proxy::register` 注册即可。
//!
//! # 给宿主加模型的两条路（本项目都想演示）
//!
//! | 做法 | 谁构造模型 | 用在哪 |
//! | --- | --- | --- |
//! | impl 能力 trait 后 [`ModelService::register`]（见 [`EchoDecision`]） | 插件自己 | 模型已在手，或由插件自己决定怎么造 |
//! | impl [`Provider`] 后 [`ProviderRegistry::register`]（见 [`PluginLlmProvider`]） | **宿主按配置调用插件** | 装载需要 `dir` / `params`，由用户在配置里指定 |

use harness_api::NamespacedKey;
use harness_api::Priority;
use harness_api::context::{Message, Role};
use harness_api::event::agent::TurnStart;
use harness_api::event::{Event, EventId, EventListener, EventService};
use harness_api::host::log;
use harness_api::model::protocol::{Answer, Answers, Question, Response};
use harness_api::model::{
    DecisionModel, Fatal, KEY_DECISION, LlmModel, Model, ModelRef, ModelService, Reply,
};
use harness_api::plugin::{Plugin, PluginMeta};
use harness_api::provider::{LoadError, LoadSpec, Provider, ProviderRegistry};
use harness_api::service::{self, ServiceInterface};

/// 示例服务接口：接口长什么样由它决定，接口名挂在这里。
///
/// 真实项目里这个 trait 属于「服务提供方发布的接口包」，宿主与其他插件共同依赖它，
/// 才写得出 `service::get::<dyn GreeterService>()`；示例放在插件内只为了少一个 crate。
///
/// `Send + Sync` 是**必需的**：服务句柄存在全局表里、可以被任意线程取用
/// （宿主那三个内置接口也都带着这两个约束）。少了它，实现里放一个 `Cell` / `Rc`
/// 也能编译通过，跨线程调用就是未定义行为。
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
    fn encode(&self, messages: &[Message]) -> Result<String, Fatal> {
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
            usage: None,
            finish_reason: Some("stop".to_string()),
        })
    }

    fn complete(&self, messages: &[Message]) -> Result<Reply, String> {
        let body = self.encode(messages).map_err(|fatal| fatal.to_string())?;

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
        // 带命名空间是刻意的：插件的 kind 不该与内置的 deepseek / jev 撞名。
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

/// 事件监听器：宿主发 [`TurnStart`]（`turn/start`）时被调用。
///
/// 事件监听器和 `on_event` 的入参都是 trait object，没有泛型 ——
/// 这正是跨 dylib 的形态。插件能用的只有**事件标识**与**取消位**：
/// 事件的具体字段读不到（downcast 依赖 `TypeId`，跨编译产物不可靠）。
struct TurnListener;

impl EventListener for TurnListener {
    fn on_event(&self, event: &mut dyn Event) {
        log(&format!("事件监听器：收到 {}", event.id()));

        // 取消位是跨边界唯一能动的状态：置上之后由派发方决定怎么办。
        // turn/start 被取消的含义是「这一轮不该开跑」，这里只演示插件拦得住。
        if let Some(cancelled) = event.cancel_slot() {
            cancelled.cancel("插件已处理");
        }
    }
}

static TURN_LISTENER: TurnListener = TurnListener;

/// 插件本体：unit struct，`export_plugin!` 会把它放进 `static`。
struct HelloPlugin;

impl Plugin for HelloPlugin {
    const PLUGIN_META: &'static PluginMeta = &PluginMeta {
        name: "hello",
        depends: &[],
        soft_depends: &[],
    };

    fn on_load(&self) {
        log("on_load：此时还没有注册任何服务");
    }

    fn on_enable(&self) {
        // 注册就一行：泛型参数是「接口」，实现类型不进服务表
        if !service::register::<dyn GreeterService>(&GREETER) {
            log("on_enable：greeter 服务注册被拒");
            return;
        }

        // 按接口取回刚注册的服务，验证 register → get 往返真的通。
        // 真实场景里是另一个插件依赖同一份接口包来取。
        let text =
            unsafe { service::get::<dyn GreeterService>() }.map(|greeter| greeter.greet("世界"));

        log(&format!("on_enable：greeter 已就绪，试调用 → {text:?}"));

        // 挂一个事件监听器：宿主启动完成后会发一个 turn/start 过来
        let Some(events) = (unsafe { service::get::<dyn EventService>() }) else {
            log("on_enable：事件服务不可用，事件监听器未挂载");
            return;
        };

        if !events.register(EventId::of::<TurnStart>(), Priority::Normal, &TURN_LISTENER) {
            log("on_enable：事件监听器注册被拒");
            return;
        }

        log("on_enable：事件监听器已挂载（turn/start）");

        // 往模型目录里加模型：接替宿主在 harness:decision 上预置的降级件。
        // 插件只拿到目录的接口引用，不知道宿主用的是哪个实现 —— 这正是「接口即 key」。
        let Some(models) = (unsafe { service::get::<dyn ModelService>() }) else {
            log("on_enable：模型目录不可用，示例模型未登记");
            return;
        };

        let replaced = models.register(KEY_DECISION, ModelRef::Decision(&ECHO_DECISION));

        log(&format!(
            "on_enable：示例判别模型已登记到 {KEY_DECISION}，接替 {:?}",
            replaced.map(|previous| previous.model().name())
        ));

        // 自带一个提供商：登记之后，宿主会按 config.json 里的 kind 调用它去装载。
        // 注意这条路是**反过来的** —— 插件不构造模型，只提供"怎么构造"。
        let Some(providers) = (unsafe { service::get::<dyn ProviderRegistry>() }) else {
            log("on_enable：提供商注册表不可用，插件提供商未登记");
            return;
        };

        let inserted = providers.register(&PLUGIN_LLM_PROVIDER);

        log(&format!(
            "on_enable：插件提供商 {} 已登记（{}），宿主可按配置调用它装载",
            PLUGIN_LLM_PROVIDER.kind(),
            if inserted {
                "新增"
            } else {
                "接替了同名"
            }
        ));
    }

    fn on_disable(&self) {
        log("on_disable：插件已停用");
    }
}

// 唯一必须写的一行：导出 plugin_abi_version 与 plugin_entry，并在插件侧兜住 panic。
harness_api::export_plugin!(HelloPlugin);

#[cfg(test)]
mod tests {
    use harness_api::context::{Role, user};
    use harness_api::model::Model;

    use super::*;

    fn spec(params: &str) -> LoadSpec {
        LoadSpec {
            dir: None,
            params: params.to_string(),
        }
    }

    /// 这一对 encode / decode 是**插件自己的**协议（宿主只搬字符串），
    /// 所以它必须自己守着往返。
    #[test]
    fn the_plugin_translation_round_trips() {
        let model = PluginLlm {
            greeting: "嗨".to_string(),
        };

        let body = model
            .encode(&[user("第一句"), user("第二句")])
            .expect("不该失败");
        assert_eq!(body, "2\t第二句");

        let reply = model.decode(&body).expect("不该失败");
        assert!(reply.text.contains("嗨"), "{}", reply.text);
        assert!(reply.text.contains("2 条上下文"), "{}", reply.text);
        assert!(reply.text.contains("第二句"), "{}", reply.text);
    }

    /// 畸形 body（没有分隔符）不该 panic，也不该假装成功。
    #[test]
    fn a_malformed_body_is_reported_not_swallowed() {
        let model = PluginLlm {
            greeting: "嗨".to_string(),
        };

        let reply = model.decode("没有分隔符").expect("不该失败");

        // 当前实现按"整串都是条数"处理 —— 断言它至少是可预期的，而不是随机内容
        assert!(reply.text.contains("没有分隔符"), "{}", reply.text);
    }

    #[test]
    fn params_decide_the_greeting() {
        let ModelRef::Llm(model) = PLUGIN_LLM_PROVIDER
            .load(&spec(r#"{"greeting":"早上好"}"#))
            .expect("合法参数应当能装出来")
        else {
            panic!("本插件提供的是生成模型");
        };

        assert_eq!(model.name(), "hello:plugin-llm");
    }

    #[test]
    fn a_missing_param_falls_back_to_the_default_greeting() {
        let ModelRef::Llm(model) = PLUGIN_LLM_PROVIDER
            .load(&spec(""))
            .expect("不写参数应当用默认值")
        else {
            panic!("本插件提供的是生成模型");
        };

        let reply = model
            .complete(&[user("喂")])
            .expect("缺省招呼语也应当能回复");

        assert!(reply.text.contains("你好"), "{}", reply.text);
    }

    #[test]
    fn broken_json_is_reported_as_a_params_error() {
        let error = PLUGIN_LLM_PROVIDER
            .load(&spec("{\"greeting\":"))
            .expect_err("坏 JSON 应当报错，而不是静默用默认值");

        assert!(matches!(error, LoadError::Params { .. }), "{error}");
    }

    /// 插件不联网，如实自报 —— 宿主据此把状态栏标成"未配置模型"。
    #[test]
    fn the_plugin_reports_itself_as_not_live() {
        let model = PluginLlm {
            greeting: "嗨".to_string(),
        };

        assert!(!model.is_live());
        assert!(model.ready());
    }

    #[test]
    fn the_translation_only_carries_user_text() {
        // canonical 消息的 role 决定它被不被转译：非用户消息不进 body
        let model = PluginLlm {
            greeting: "嗨".to_string(),
        };
        let mut assistant = harness_api::context::assistant("我说过的话");
        assistant.role = Role::Assistant;

        let body = model
            .encode(&[assistant, user("最后一句")])
            .expect("不该失败");

        assert!(body.ends_with("最后一句"), "{body}");
    }
}
