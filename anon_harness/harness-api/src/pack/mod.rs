//! 包（pack）契约：character 与 skill 的登记与取用。
//!
//! # 三种包，一套机制
//!
//! | kind | 回答的问题 | 谁能激活 |
//! | --- | --- | --- |
//! | `character` | 怎么表达（语气、命名、注释、格式、正反例） | 模型（`use_pack`）或用户 |
//! | `skill` | 怎么完成某类任务（步骤、检查清单、模板） | 模型（`use_pack`）或用户 |
//! | `agent` | agent 级规则与约束 | **仅用户 / 配置**，模型不可激活 |
//!
//! 包是**数据**：没有执行方法，正文由模型调用 `use_pack` 后注入上下文。
//! 需要真正做事的能力属于工具（[`crate::tool`]）或宿主服务，不属于包。
//!
//! # 磁盘格式（参照 opencode / dsh 的 skill 规范）
//!
//! 一个包 = 一个目录，目录名就是包名，主文件承载正文：
//!
//! ```text
//! ~/.harness/skills/coding/SKILL.md          ← 主文件（kind 定主文件名）
//! ~/.harness/skills/coding/checklist.md      ← 同目录其它文件，模型用 read_file 读
//! ```
//!
//! 主文件以 YAML front matter 开头（全部可选，`name` 缺省取目录名）：
//!
//! ```text
//! ---
//! name: coding
//! description: 编码规范与代码质量审查
//! applies: *.rs, *.toml
//! ---
//! 正文……
//! ```
//!
//! `description` 是 catalog 里给模型看的那句话（选择依据），也是旧字段 `summary` 的新名字。
//!
//! # 身份
//!
//! 身份是 `(kind, name)`：同一 `kind` 内同名覆盖（覆盖打日志），不同 `kind` 可以同名。
//! 来源（插件名 / `"local"`）是独立字段，不参与身份 —— `NamespacedKey` 留给服务身份，
//! 不拿它当类型标签。
//!
//! `Pack` 会过 dylib 边界（插件可以登记包），字段保持 `&'static`，
//! 不引入 drop glue；文件加载的包由宿主在启动时泄漏成 `'static`。

use crate::NamespacedKey;
use crate::service::ServiceInterface;

/// 包的类别。
///
/// # ⚠ 跨边界纪律
///
/// 它会过 dylib 边界；增删/重排变体是破环变更，必须同批重建宿主与全部插件
/// （开发阶段不递增 [`ABI_VERSION`](crate::ABI_VERSION)）。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum PackKind {
    /// agent 级规则与约束；只允许用户/配置选择。
    Agent,
    /// 表达风格。
    Character,
    /// 任务流程。
    Skill,
}

impl PackKind {
    /// 协议 / 日志里的名字。
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Agent => "agent",
            Self::Character => "character",
            Self::Skill => "skill",
        }
    }

    /// 由名字解析；未知名字返回 `None`（调用方负责报错）。
    pub fn from_name(value: &str) -> Option<Self> {
        match value {
            "agent" => Some(Self::Agent),
            "character" => Some(Self::Character),
            "skill" => Some(Self::Skill),
            _ => None,
        }
    }

    /// 主文件名：目录包里承载正文的那个文件。
    pub const fn main_file(self) -> &'static str {
        match self {
            Self::Agent => "AGENT.md",
            Self::Character => "CHARACTER.md",
            Self::Skill => "SKILL.md",
        }
    }

    /// 排序位置：catalog 与诊断输出按它分组。
    pub const fn rank(self) -> u8 {
        match self {
            Self::Agent => 0,
            Self::Character => 1,
            Self::Skill => 2,
        }
    }
}

/// 一个包。
#[derive(Debug)]
pub struct Pack {
    /// 类别。
    pub kind: PackKind,
    /// 名字：同 `kind` 内唯一，也是 `use_pack` 的入参。
    pub name: &'static str,
    /// 一句话说明：catalog 里显示，模型据此决定要不要激活。
    pub description: &'static str,
    /// 适用提示（glob / 语言名）：只用于 catalog，不做强制。
    pub applies: &'static [&'static str],
    /// 正文：激活后注入上下文的内容。
    pub body: &'static str,
    /// 包目录（绝对路径）：同目录的其它文件由模型 `read_file` 按需读；插件直接登记的包为空串。
    pub dir: &'static str,
    /// 来源：`"local"`（文件加载）或插件名。
    pub source: &'static str,
}

/// 包目录：按 `(kind, name)` 登记与取用（服务身份 `harness:pack`）。
///
/// 与 [`ToolService`](crate::tool::ToolService)、
/// [`ProviderService`](crate::provider::ProviderService) 同构：宿主内置一份容器并登记成服务，
/// 宿主与插件都经服务表取到同一个实例。
pub trait PackService: Send + Sync {
    /// 登记一个包；同 `kind` 同名覆盖。
    ///
    /// 返回 `true` = 已接受（新增或接替）；`false` = 被拒（名字为空）。
    /// 接替事实由实现打日志，不从返回值泄漏。
    fn register(&self, pack: &'static Pack) -> bool;

    /// 按 `(kind, name)` 取包。
    fn get(&self, kind: PackKind, name: &str) -> Option<&'static Pack>;

    /// 列出包；`kind` 为 `None` 时返回全部。
    ///
    /// 顺序确定：先按 kind，再按名字 —— catalog、日志与诊断都依赖它可复现。
    fn list(&self, kind: Option<PackKind>) -> Vec<&'static Pack>;
}

impl ServiceInterface for dyn PackService + 'static {
    const NAME: NamespacedKey = NamespacedKey::new("harness", "pack");
}
