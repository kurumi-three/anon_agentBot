//! 模型能力契约：**生成**、**判别**与**向量**，以及管理它们的模型目录。
//!
//! 契约在 `harness-api`、默认目录实现在 `harness-core` —— 与事件服务的分工同构：
//! 插件既可以接管整个目录，也可以只往里加模型，两条路都要求类型跨 dylib 可见。
//!
//! # 三种能力，三个 trait
//!
//! | 能力 | 形状 | 入口 trait |
//! | --- | --- | --- |
//! | **生成**（chat completion） | 一段上下文进、一条回复出 | [`LlmModel`] |
//! | **判别**（typed decision） | 一段 state + 问题进、概率分布出 | [`DecisionModel`] |
//! | **向量**（embedding） | 一批文本进、一批向量出 | [`Embedding`] |
//!
//! 三者不可互换：判别与向量模型**都不生成文本**，把它们塞进生成接口是类型错配。
//! 公共部分（身份、就绪、预热）在 [`Model`]，目录据此做统一状态与统一预热。
//!
//! # 与「提供商」（provider）的分工
//!
//! 本模块是**能力契约**；谁把模型装出来是 `harness-core` 的 `provider` 模块。
//! 提供商只产出 [`ModelRef`]，调用期不再经过它。插件自带后端不需要提供商：
//! 直接实现上面的能力 trait 再登记进目录即可。
//!
//! # 跨边界约定
//!
//! 这些接口会返回所属权堆内存（`Answers`、`Vec<Vec<f32>>`），可能由插件分配、宿主释放。
//! 前提是**同一工具链 + 同一分配器**；破坏它的是：任一侧自定义 `#[global_allocator]`、
//! Windows 上一侧 `crt-static`、两侧 rustc 版本不一致。
//!
//! # 模型目录（[`ModelService`]）
//!
//! 目录是"哪些模型可用"的清单（同 key 重复登记即替换），服务表是"这个接口由谁在位"
//! （同 key 只有一个赢家）。目录自己作为服务（`harness:model`）注册，
//! 所以常规扩展点是"往目录里加模型"，而不是"顶替目录"。

pub mod llm;
pub mod protocol;

pub use llm::{Delta, Fatal, LlmModel, ModelOptions, Reasoning, Reply};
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
/// （本地权重后端冷启动要加载大模型，必须把它移出首个请求）。
pub trait Model: Send + Sync {
    /// 身份名：`&'static str`，用于状态快照、日志与断言。
    fn name(&self) -> &'static str;

    /// 是否真的可用（未安装 / 未配置时返回 `false`）。
    fn ready(&self) -> bool;

    /// 预热；默认什么都不做。
    fn prewarm(&self) {}

    /// 展示名（可以动态，来自配置）；身份名必须是 `&'static str`，两者不能互换。
    fn label(&self) -> String {
        self.name().to_string()
    }
}

/// 判别模型：一段 state + 一组问题进，概率分布出。
///
/// 接口刻意做成**通用问答**（`decide(state, questions)` 原形），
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
/// 光有 `&dyn Model` 取不回具体能力方法，`Any` 下转型跨 dylib 又不可靠，
/// 所以用枚举摆明已知能力。
///
/// # ⚠ 跨边界纪律
///
/// 它会过 dylib 边界，**判别式是 ABI 的一部分**：变体增删/重排会让旧插件的写入被
/// 静默读成另一个变体。任何变体变动都必须同批重建宿主与全部插件（开发阶段不递增
/// [`crate::ABI_VERSION`]）。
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
    /// 身份名（不是展示名：`Model::label()` 才带配置里的动态信息）。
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
