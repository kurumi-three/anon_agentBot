//! 模型能力契约：**生成**、**判别**与**向量**，以及管理它们的模型目录。
//!
//! # 为什么在契约层
//!
//! "万物皆插件"：插件既可以**接管**整个目录（自己实现 [`ModelService`]），
//! 也可以只**往目录里加模型**（注册一个 [`DecisionModel`] / [`Embedding`] 实现）。
//! 两条路都要求这些类型跨 dylib 可见，所以契约留在 `harness-api`，
//! 默认目录实现（`DefaultModelService`）在 `harness-core` —— 与
//! [`EventService`](crate::event::EventService) 的分工完全同构。
//!
//! # 三种能力，三个 trait
//!
//! | 能力 | 形状 | 入口 trait |
//! | --- | --- | --- |
//! | **生成**（chat completion） | 一段上下文进、一条回复出 | [`LlmModel`] |
//! | **判别**（typed decision） | 一段 state + 问题进、概率分布出 | [`DecisionModel`] |
//! | **向量**（embedding） | 一批文本进、一批向量出 | [`Embedding`] |
//!
//! 三者不可互换：jev 与 laya **都不生成文本**，把它们塞进生成接口是类型错配。
//! 公共部分（身份、就绪、预热）在 [`Model`]，目录据此做统一状态与统一预热。
//!
//! # 与「提供商」（provider）的分工
//!
//! 本模块是**能力契约**：调用方按它调用。
//! 谁把模型**装出来**（从磁盘读权重、按配置连远端）是 `harness-core` 的 `provider` 模块 ——
//! 提供商只负责产出 [`ModelRef`]，调用期不再经过它。
//! 插件提供后端不需要提供商：直接实现上面的能力 trait 再登记进目录即可。
//!
//! # 跨边界的真实约定
//!
//! 这里的接口会**返回所属权堆内存**（`Answers` 里有 `String` 与 `Vec`，`embed` 返回 `Vec<Vec<f32>>`），
//! 而它们可能由插件分配、由宿主释放。这在**同一工具链 + 同一分配器**下是成立的：
//! 两侧都用 Rust 默认的 `System` 分配器（Windows 上落到进程堆 `GetProcessHeap`，Linux 上落到 libc），
//! 因此分配与释放落在同一个堆上。既有的 `Cancelled::cancel(impl Into<String>)` 与
//! `GreeterService::greet(..) -> String` 已经是同一形态。
//!
//! 会打破它的三件事，属于**插件契约的一部分**，宿主与插件都必须遵守：
//!
//! 1. 任何一侧自定义 `#[global_allocator]`（mimalloc / jemalloc 等）；
//! 2. Windows 上一侧 `crt-static`、另一侧不是；
//! 3. 两侧 rustc 版本不一致（trait vtable 布局，含 [`ModelRef::model`] 用到的 trait upcasting）。
//!
//! 这三条与既有的"破坏性改动只需插件与宿主同步重编译"是同一层约定，不新增机制。
//!
//! # 模型目录（[`ModelService`]）
//!
//! 目录是"**哪些模型可用**"的清单：一个 [`NamespacedKey`] 对应一个模型，多个模型共存。
//! 这与宿主服务表（[`crate::service`]）刻意不同 —— 服务表是"**这个接口由谁在位**"，
//! 同一个 key 只有一个赢家、按优先级接替；目录则允许任意多个条目，同 key 重复登记就是**替换**。
//!
//! 目录自己作为**一个**服务注册进服务表（身份 `harness:model`），
//! 因此常规扩展点是"往目录里加模型"，而不是"顶替目录"。

pub mod llm;
pub mod protocol;

pub use llm::{Fatal, LlmModel, Reply};
pub use protocol::{Answer, Answers, OptionProbability, Question, QuestionKind, Response};

use crate::NamespacedKey;
use crate::service::ServiceInterface;

/// canonical key：生成模型。
pub const KEY_LLM: NamespacedKey = NamespacedKey::new("harness", "llm");

/// canonical key：判别模型。
pub const KEY_DECISION: NamespacedKey = NamespacedKey::new("harness", "decision");

/// canonical key：向量模型。
pub const KEY_EMBEDDING: NamespacedKey = NamespacedKey::new("harness", "embedding");

/// 所有模型的公共能力。
///
/// 三种方法的分工：前两个供目录做**统一状态**，第三个供目录做**统一预热**
/// （jev 冷启动要加载 1.7GB，必须把它移出首个请求）。
pub trait Model: Send + Sync {
    /// 身份名：`&'static str`，用于状态快照、日志与断言。
    fn name(&self) -> &'static str;

    /// 是否真的可用（未安装 / 未配置时返回 `false`）。
    fn ready(&self) -> bool;

    /// 预热；默认什么都不做。
    fn prewarm(&self) {}

    /// 展示名：给界面与日志用；默认就是 [`Model::name`]。
    ///
    /// 单独立一个方法，是因为展示名可以**动态**（`deepseek:deepseek-flash` 里的模型名来自配置），
    /// 而身份名必须是 `&'static str` —— 状态快照与跨边界断言都要用它。
    fn label(&self) -> String {
        self.name().to_string()
    }
}

/// 判别模型：一段 state + 一组问题进，概率分布出。
///
/// 接口刻意做成**通用问答**（jev 的 `decide(state, questions)` 原形），
/// 具体问什么由调用方决定。调用方应把它收窄成具名场景，别把通用形状直接散到业务里。
///
/// 不可用时返回 `None`（未接入、超时、后端崩溃……），**调用方的义务是走规则层**。
pub trait DecisionModel: Model {
    /// 一次判定。
    ///
    /// `state` 是调用方压缩过的语境，**不是原始上下文** —— 后端总长上限 512 token。
    fn decide(&self, state: &str, questions: &[Question]) -> Option<Answers>;
}

/// 向量模型：一批文本进，一批向量出。
///
/// 不可用时返回 `None`；调用方回退到关键词检索。
pub trait Embedding: Model {
    /// 逐条编码，返回顺序与输入一致。
    fn embed(&self, texts: &[&str]) -> Option<Vec<Vec<f32>>>;
}

/// 目录里的一条：对某个模型的引用。
///
/// 存在的理由：光有 `&dyn Model` 取不回 [`LlmModel::complete`] /
/// [`DecisionModel::decide`] / [`Embedding::embed`]，而 `Any` 向下转型跨 dylib 不可靠
/// （`TypeId` 只在单个编译产物内唯一）。枚举把"已知的模型能力"摆明 ——
/// 新增一种能力就是加一个变体，是个看得见的动作。
///
/// # ⚠ 跨边界纪律
///
/// 本类型会过 dylib 边界（插件往目录里登记模型），因此它的**判别式是 ABI 的一部分**：
/// 加 / 删 / 重排变体会让旧插件的写入被新宿主读成另一个变体 —— **不会报错，只会静默错位**。
/// 任何变体变动都必须同时 +1 [`crate::ABI_VERSION`]，让旧插件在加载阶段被明确拒绝。
/// 变体只应**追加在末尾**，且追加也算破坏性变更。
#[derive(Clone, Copy)]
pub enum ModelRef {
    /// 生成模型。
    Llm(&'static dyn LlmModel),
    /// 判别模型。
    Decision(&'static dyn DecisionModel),
    /// 向量模型。
    Embedding(&'static dyn Embedding),
}

impl ModelRef {
    /// 上转型成公共能力视图（trait upcasting），统一预热与状态检查走它。
    pub fn model(self) -> &'static dyn Model {
        match self {
            Self::Llm(model) => model,
            Self::Decision(model) => model,
            Self::Embedding(model) => model,
        }
    }

    /// 能力名（`llm` / `decision` / `embedding`）：给配置校验与诊断用。
    ///
    /// 装配期据此确认"装出来的能力"与"配置里写的槽位"是否一致 ——
    /// 否则把判别模型写进 `llm` 槽位会一路静默到调用期才炸。
    pub fn capability(self) -> &'static str {
        match self {
            Self::Llm(_) => "llm",
            Self::Decision(_) => "decision",
            Self::Embedding(_) => "embedding",
        }
    }
}

/// 手写 `Debug`：被引用的模型是 trait object，没有 `Debug`，
/// 但日志与测试需要一条能读的摘要 —— 能力 + 身份名就够了。
impl std::fmt::Debug for ModelRef {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(
            formatter,
            "ModelRef({}: {})",
            self.capability(),
            self.model().name()
        )
    }
}

/// 目录里一条的状态快照。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ModelStatus {
    /// 登记用的 key。
    pub key: NamespacedKey,
    /// 模型的**身份名**（`Model::name()`）。
    ///
    /// 注意它不是展示名：`Model::label()` 才带配置里的动态信息（同一个 `deepseek`
    /// 可以是 flash 也可以是 reasoner）。状态快照要展示名时，需另从模型取得。
    pub name: &'static str,
    /// 是否可用。
    pub ready: bool,
}

impl ModelStatus {
    /// 从 key 与引用取快照。
    pub fn of(key: NamespacedKey, model: ModelRef) -> Self {
        let model = model.model();

        Self {
            key,
            name: model.name(),
            ready: model.ready(),
        }
    }

    /// 一行可读描述，给启动日志与状态栏用。
    pub fn label(&self) -> String {
        let state = if self.ready { "就绪" } else { "未接入" };

        format!("{}（{}）", self.key, state)
    }
}

/// 模型目录：按 [`NamespacedKey`] 登记与取用模型。
///
/// 插件可以**接管**它（注册自己的实现到 `harness:model`），
/// 也可以只往里加模型 —— 后者是常规扩展方式。
pub trait ModelService: Send + Sync {
    /// 登记一个模型；同 key 已存在时**替换**，并把被替下来的那个返回。
    fn register(&self, key: NamespacedKey, model: ModelRef) -> Option<ModelRef>;

    /// 按 key 取模型。
    fn get(&self, key: NamespacedKey) -> Option<ModelRef>;

    /// 已登记的 key（已排序），用于诊断与日志。
    fn names(&self) -> Vec<String>;

    /// 统一预热全部模型。
    fn prewarm(&self);

    /// 统一状态快照（按 key 排序）。
    fn status(&self) -> Vec<ModelStatus>;
}

impl ServiceInterface for dyn ModelService + 'static {
    const NAME: NamespacedKey = NamespacedKey::new("harness", "model");
}

#[cfg(test)]
mod tests {
    use super::*;

    struct FakeDecision;

    impl Model for FakeDecision {
        fn name(&self) -> &'static str {
            "fake-decision"
        }

        fn ready(&self) -> bool {
            true
        }
    }

    impl DecisionModel for FakeDecision {
        fn decide(&self, _state: &str, _questions: &[Question]) -> Option<Answers> {
            None
        }
    }

    static FAKE_DECISION: FakeDecision = FakeDecision;

    /// 假生成模型：覆盖 `label`，验证展示名可以动态。
    struct FakeLlm;

    impl Model for FakeLlm {
        fn name(&self) -> &'static str {
            "fake-llm"
        }

        fn ready(&self) -> bool {
            true
        }

        fn label(&self) -> String {
            "fake-llm:v1".to_string()
        }
    }

    impl LlmModel for FakeLlm {
        fn is_live(&self) -> bool {
            false
        }

        fn encode(&self, messages: &[crate::context::Message]) -> Result<String, Fatal> {
            Ok(messages.len().to_string())
        }

        fn decode(&self, _body: &str) -> Result<Reply, String> {
            Ok(Reply {
                text: "ok".to_string(),
                reasoning: None,
                usage: None,
                finish_reason: None,
            })
        }

        fn complete(&self, _messages: &[crate::context::Message]) -> Result<Reply, String> {
            Ok(Reply {
                text: "ok".to_string(),
                reasoning: None,
                usage: None,
                finish_reason: None,
            })
        }
    }

    static FAKE_LLM: FakeLlm = FakeLlm;

    #[test]
    fn service_key_is_harness_model() {
        assert_eq!(
            <dyn ModelService as ServiceInterface>::NAME.to_string(),
            "harness:model"
        );
    }

    #[test]
    fn canonical_keys_are_namespaced_under_harness() {
        assert_eq!(KEY_LLM.to_string(), "harness:llm");
        assert_eq!(KEY_DECISION.to_string(), "harness:decision");
        assert_eq!(KEY_EMBEDDING.to_string(), "harness:embedding");
    }

    #[test]
    fn model_ref_upcasts_to_the_common_view() {
        let reference = ModelRef::Decision(&FAKE_DECISION);

        assert_eq!(reference.model().name(), "fake-decision");
        assert!(reference.model().ready());
    }

    #[test]
    fn every_capability_upcasts_through_the_same_view() {
        let llm = ModelRef::Llm(&FAKE_LLM);

        assert_eq!(llm.model().name(), "fake-llm");
        // 展示名由实现覆盖，默认实现（= name）不参与
        assert_eq!(llm.model().label(), "fake-llm:v1");
    }

    #[test]
    fn model_status_snapshots_the_backend() {
        let status = ModelStatus::of(KEY_DECISION, ModelRef::Decision(&FAKE_DECISION));

        assert!(status.ready);
        assert_eq!(status.label(), "harness:decision（就绪）");
    }

    #[test]
    fn default_prewarm_is_a_no_op() {
        // 默认方法体存在，后端才可以不实现它
        FAKE_DECISION.prewarm();
    }
}
