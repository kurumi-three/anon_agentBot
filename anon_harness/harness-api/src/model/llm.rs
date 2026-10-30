//! 生成模型的能力契约：一段上下文进、一条回复出，中间那一段由**转译**负责。
//!
//! 这一层刻意只做**一次调用**：工具、流式、重试与编排都不在这里。
//! 上下文由 [`History`](crate::context::History) 管理与提供。
//!
//! # 为什么在契约层
//!
//! 与 [`DecisionModel`](super::DecisionModel) / [`Embedding`](super::Embedding) 同理：
//! 「万物皆插件」要求插件能**提供自己的生成后端**（换一个 OpenAI 兼容服务、接本地推理），
//! 那就必须有一个跨 dylib 可见的接口。降级件与真实后端（DeepSeek）都实现它。
//!
//! # 转译（encode / decode）
//!
//! [`crate::context::Message`] 是 harness **内部构建消息用的契约**：它只描述"说了什么"，
//! 不描述任何后端要的形状。真正发出去的那份请求体由**各后端自己**构建 ——
//! 所以转译是 [`LlmModel`] 契约的一部分，每个实现者都必须给出自己那一份。
//!
//! ```text
//! Message ──encode──▶ 本后端的请求体（JSON / 表单 / 一段 prompt）
//! Reply   ◀─decode─── 本后端的响应体
//! ```
//!
//! 于是 harness 侧永远只认识 [`Message`] 与 [`Reply`]，后端的形状不外泄；
//! 换一个后端 = 换一份 encode/decode，harness 与别的后端都不动。
//!
//! 两条纪律：
//!
//! 1. **encode 是整请求级的**：拿到的是完整的 `&[Message]`，不是逐条映射。
//!    真实后端要求在请求级别做决定 —— 配对校验（`assistant(tool_calls)` 必须紧跟同序号的
//!    `tool`）、按位置或条件编码（同一条消息在不同轮次可以编码成不同形状）、
//!    甚至换一种表征（把整个序列拍成一段带角色标记的 prompt）。
//! 2. **不认识就拒绝**：canonical 里出现了本后端编码不了的东西，返回 [`Fatal::Unsupported`]
//!    并**点名字段**，绝不静默丢弃。丢弃是无声的数据损坏（少一个 id 换回来的是 400
//!    而不是编译错误），而拒绝会立刻逼出真问题：这个字段到底该不该出现在 canonical 层。
//!
//! # 与其它两种能力的分工
//!
//! | 能力 | 形状 |
//! | --- | --- |
//! | **生成**（本模块） | 一段上下文进、一条回复出 |
//! | 判别 | 一段 state + 问题进、概率分布出 |
//! | 向量 | 一批文本进、一批向量出 |
//!
//! 三者不可互换，所以是三个 trait，而不是一个「万能模型」trait。

use crate::agent::Usage;
use crate::context::Message;
use crate::model::Model;

/// 请求无法构造的原因。
///
/// 点名字段是**结构性**的，不是文案约定：读到它的人立刻知道是谁没被编码、该去哪里看。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Fatal {
    /// canonical 里出现了本后端编码不了的东西。
    Unsupported {
        /// canonical 消息里的字段名（如 `tool_calls`）。
        field: &'static str,
        /// 为什么编码不了（一句话，给人看）。
        why: &'static str,
    },
    /// 组装请求体时失败（序列化、必填项缺失等）。
    Build {
        /// 可读原因。
        reason: String,
    },
}

impl Fatal {
    /// 某个 canonical 字段编码不了。
    pub const fn unsupported(field: &'static str, why: &'static str) -> Self {
        Self::Unsupported { field, why }
    }

    /// 组装请求体时失败。
    pub fn build(reason: impl Into<String>) -> Self {
        Self::Build {
            reason: reason.into(),
        }
    }

    /// 涉及的是哪个 canonical 字段（非字段类失败为 `None`）。
    pub const fn field(&self) -> Option<&'static str> {
        match self {
            Self::Unsupported { field, .. } => Some(field),
            Self::Build { .. } => None,
        }
    }
}

impl std::fmt::Display for Fatal {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Unsupported { field, why } => {
                write!(formatter, "canonical 字段「{field}」无法编码：{why}")
            }
            Self::Build { reason } => write!(formatter, "请求体构造失败：{reason}"),
        }
    }
}

impl std::error::Error for Fatal {}

/// 生成模型：一次调用换一条回复。
///
/// 继承 [`Model`]：身份（`name` / `ready` / `prewarm`）是三种能力的公共部分，
/// 目录据此做统一状态与统一预热。
pub trait LlmModel: Model {
    /// 是否真的会调用远端/本地推理（降级件返回 `false`）。
    ///
    /// 界面用它提示用户"当前没有真后端"，而不是让用户以为模型真的回了话。
    fn is_live(&self) -> bool;

    /// canonical 上下文 → **本后端**的实际请求体。
    ///
    /// 返回 `String` 而不是某个强类型：各家请求形状差异极大（JSON、表单、
    /// 把整个序列拍成一段 prompt），契约层不替实现者选；本 crate 也**零第三方依赖**，
    /// 不认识 `serde` —— 序列化由实现者用自己的依赖栈做。
    ///
    /// 失败时必须说明是**哪个 canonical 字段**编码不了（[`Fatal::Unsupported`]），
    /// 而不是丢掉它继续。
    fn encode(&self, messages: &[Message]) -> Result<String, Fatal>;

    /// **本后端**的实际响应体 → canonical 回复。
    fn decode(&self, body: &str) -> Result<Reply, String>;

    /// 单次调用：`messages` 是本次请求要带的**完整上下文**（含历史），顺序即对话顺序。
    ///
    /// 失败时返回可读原因，由界面原样展示 —— 这一层不定义错误类型，
    /// 因为调用方对失败的处理只有一种：把原因说给人听。
    fn complete(&self, messages: &[Message]) -> Result<Reply, String>;
}

/// 一次生成调用的结果。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Reply {
    /// 助手正文。
    pub text: String,
    /// thinking 模式的推理内容（非思考模式为 `None`）。
    pub reasoning: Option<String>,
    /// 用量统计（后端没给就是 `None`）。
    pub usage: Option<Usage>,
    /// 后端给出的结束原因，原样保留 —— 怎么解释由调用方决定。
    pub finish_reason: Option<String>,
}

/// 把一次生成的结果升格成上下文里的一条助手消息。
///
/// 这条转换刻意**只有一个出处**：`Reply` 与 [`Message`] 的字段高度重叠，
/// 若由各调用方自己抄字段，`Reply` 一长字段就会出现静默漏抄。
///
/// 边界规则：**消息只承载内容，调用的元数据走事件** ——
/// 因此 `usage` 与 `finish_reason` 刻意不进消息（它们由调用方放进
/// `AssistantMessage` / `TurnEnd` 事件），这里把它们显式丢掉，而不是忘记。
impl From<Reply> for Message {
    fn from(reply: Reply) -> Self {
        let Reply {
            text,
            reasoning,
            usage: _,
            finish_reason: _,
        } = reply;

        let mut message = Message::assistant(text);
        message.reasoning_content = reasoning;
        message
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::context::Role;

    #[test]
    fn a_reply_becomes_an_assistant_message() {
        let reply = Reply {
            text: "答案".to_string(),
            reasoning: Some("推理".to_string()),
            usage: Some(Usage::new(1, 2, 3)),
            finish_reason: Some("stop".to_string()),
        };

        let message = Message::from(reply);

        assert_eq!(message.role, Role::Assistant);
        assert_eq!(message.content.as_deref(), Some("答案"));
        assert_eq!(message.reasoning_content.as_deref(), Some("推理"));
        // 调用元数据不进消息：它是事件侧的东西
        assert!(!message.is_tool_call());
        assert_eq!(message.tool_call_id, None);
    }

    #[test]
    fn a_fatal_names_the_field_it_could_not_encode() {
        let fatal = Fatal::unsupported("tool_calls", "尚未实现");

        assert_eq!(fatal.field(), Some("tool_calls"));
        assert!(fatal.to_string().contains("tool_calls"), "{fatal}");
    }

    #[test]
    fn a_build_failure_carries_no_field() {
        let fatal = Fatal::build("序列化失败");

        assert_eq!(fatal.field(), None);
        assert!(fatal.to_string().contains("序列化失败"), "{fatal}");
    }
}
