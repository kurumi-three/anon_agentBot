//! 系统提示契约：**段（section）** 的登记与取用（服务身份 `harness:prompt`）。
//!
//! # 提示是派生数据，段是扩展点
//!
//! 会话起始的 system 提示由宿主**一次**组装（实现见 `harness-core/src/prompt`），
//! 此后 `use_pack` 追加的正文进历史。组装材料分两类：
//!
//! | 来源 | 是什么 | 谁能改 |
//! | --- | --- | --- |
//! | 槽位（[`PromptSlot`]） | 宿主动态产出的块：agent 包正文、包 catalog | 宿主 |
//! | 段（[`PromptSection`]） | 静态文本：宿主内置的工作纪律、插件加的约定 | 宿主 + 插件 |
//!
//! 插件经 [`PromptService::register`] 追加段；**怎么拼**（槽位顺序、块分隔、保留名）
//! 归宿主，插件只提供正文。这样「提示里有什么」可以扩展，「提示不能被谁偷偷改掉」也成立。
//!
//! 宿主自己不写提示词文本：agent 规则、表达风格、任务流程都来自 `~/.harness/` 的三个目录
//! （首次运行写入默认内容）。`harness:prompt` 管的是**段**，不是默认文案。
//!
//! # 保留名
//!
//! 宿主渲染的两块（agent 包正文、catalog）占着 `agent` / `catalog` 两个名字，
//! 声明在 [`RESERVED`]：插件注册同名段会被拒并告警。这不是权限问题，是**来源可解释**问题 ——
//! 提示里出现标着 agent 的那一块，就必须真的是宿主从 `agents/` 取来的正文。
//!
//! 保留名只挡「按段覆盖」；整个容器仍可能被服务表按优先级接替 —— 那是所有默认件的
//! 通用规则（宿主同样可以被插件顶掉），不是提示独有的缺口。
//!
//! # 边界纪律
//!
//! 段会过 dylib 边界，字段全是 `&'static str`，不引入 drop glue（与 [`crate::pack::Pack`]
//! 同一条前提）。增删字段、增删槽位变体都是破环变更：开发阶段 `ABI_VERSION` 固定 1，
//! 必须同批重建宿主与全部插件。

use crate::NamespacedKey;
use crate::service::ServiceInterface;

/// agent 级内容（`agents/` 里选中的包正文）在日志与诊断里的名字。
pub const NAME_AGENT: &str = "agent";

/// 包 catalog 在日志与诊断里的名字。
pub const NAME_CATALOG: &str = "catalog";

/// 宿主保留名：插件注册这些名字的段会被拒。
///
/// 这两个名字对应宿主**自己渲染的两块**（不是登记进来的段）：agent 槽的包正文与 catalog。
/// 保留它们是为了让「谁产出了这段文字」在日志里只有一种解释 ——
/// 插件想加内容可以，但别假装自己是宿主产出的那一块。
pub const RESERVED: &[&str] = &[NAME_AGENT, NAME_CATALOG];

/// 段的槽位：**声明顺序即渲染顺序**。
///
/// # ⚠ 跨边界纪律
///
/// 它会过 dylib 边界；增删/重排变体是破环变更，必须同批重建宿主与全部插件
/// （开发阶段不递增 [`ABI_VERSION`](crate::ABI_VERSION)）。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum PromptSlot {
    /// agent 级约束：`agents/` 里选中的包正文在前，插件追加的段随后。
    Agent,
    /// 补充纪律：宿主不写文本，插件自己的段按注册顺序排在这里。
    Rules,
    /// 可用包目录：由宿主按 `harness:pack` 生成，插件段随后。
    Catalog,
    /// 其他补充：插件内容的主要去处，排在提示末尾（模型对靠后的内容更敏感）。
    Extra,
}

impl PromptSlot {
    /// 协议 / 日志里的名字。
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Agent => "agent",
            Self::Rules => "rules",
            Self::Catalog => "catalog",
            Self::Extra => "extra",
        }
    }

    /// 渲染位置：宿主按它排序（同槽位内保持注册顺序）。
    pub const fn rank(self) -> u8 {
        match self {
            Self::Agent => 0,
            Self::Rules => 1,
            Self::Catalog => 2,
            Self::Extra => 3,
        }
    }
}

/// 一段静态提示文本。
#[derive(Debug)]
pub struct PromptSection {
    /// 槽位：决定它渲染在哪一段区域。
    pub slot: PromptSlot,
    /// 段名：非保留名内唯一，也是同名覆盖的依据。
    pub name: &'static str,
    /// 来源：`"harness"`（宿主内置）或插件名 —— 覆盖时打日志用。
    pub source: &'static str,
    /// 渲染成 `## 标题`；空串表示不加标题。
    pub title: &'static str,
    /// 正文：原样进提示，宿主不做任何插值或转义。
    pub body: &'static str,
}

/// 段容器（服务身份 `harness:prompt`）+ 当前的 agent 选择。
///
/// 与 [`ToolService`](crate::tool::ToolService)、[`PackService`](crate::pack::PackService)
/// 同构：宿主内置一份容器并登记成服务，宿主与插件都经服务表取到同一个实例。
///
/// 比另外两个容器多出来的只有 agent 选择：那是「用哪份 agent 级规则」的运行期状态，
/// 配置在启动时写入，界面将来也能改（同名接口只有一份实现在位，所以选择只能放在这里）。
pub trait PromptService: Send + Sync {
    /// 登记一段；`true` = 已接受（新增或替换）。
    ///
    /// 拒绝的两种情况：名字为空、名字是宿主保留名（[`RESERVED`]）。
    /// 被拒事实由实现打日志，不从返回值泄漏。
    fn register(&self, section: &'static PromptSection) -> bool;

    /// 列出全部段，顺序确定：先按槽位（[`PromptSlot::rank`]），再按注册顺序。
    ///
    /// 顺序确定是硬要求：渲染结果与日志都依赖它可复现。
    fn list(&self) -> Vec<&'static PromptSection>;

    /// 当前（显式）选中的 agent 包名；`None` = 未选，渲染时缺省用 `default`。
    fn agent(&self) -> Option<String>;

    /// 换掉当前 agent 包名；`None` 或空串表示回到缺省（`default`）。
    ///
    /// 选择入口是宿主配置与界面，模型不能调用（`use_pack` 的 `kind` 不含 agent）。
    fn set_agent(&self, name: Option<&str>);
}

impl ServiceInterface for dyn PromptService + 'static {
    const NAME: NamespacedKey = NamespacedKey::new("harness", "prompt");
}
