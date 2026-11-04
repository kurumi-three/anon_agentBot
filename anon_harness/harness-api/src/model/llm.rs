//! 生成模型的能力契约：一段上下文进、一条回复出。
//!
//! 转译（encode / decode）是契约的一部分：harness 内部只认识 [`Message`] 与 [`Reply`]，
//! 发出去的请求体形状由各后端自己决定，换后端只换一份 encode/decode。
//!
//! 两条纪律：
//! 1. **encode 是整请求级的** —— 拿到完整 `&[Message]`，配对校验、按位置编码都在请求级做；
//! 2. **不认识就拒绝** —— 出现本后端编码不了的字段时返回 [`Fatal::Unsupported`] 并点名字段，
//!    绝不静默丢弃（丢弃是无声的数据损坏）。

use crate::agent::Usage;
use crate::context::Message;
use crate::model::Model;

/// 请求无法构造的原因；点名字段是结构性的，不是文案约定。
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

/// 生成模型：一次调用换一条回复。身份（`name` / `ready` / `prewarm`）继承自 [`Model`]。
pub trait LlmModel: Model {
    /// 是否真的会调用远端/本地推理（降级件返回 `false`）。
    fn is_live(&self) -> bool;

    /// canonical 上下文 → 本后端的实际请求体。
    ///
    /// 返回 `String`：各家请求形状差异极大，且本 crate 零第三方依赖，序列化由实现者自己做。
    /// 失败时必须说明是哪个 canonical 字段编码不了（[`Fatal::Unsupported`]）。
    fn encode(&self, messages: &[Message]) -> Result<String, Fatal>;

    /// 本后端的实际响应体 → canonical 回复。
    fn decode(&self, body: &str) -> Result<Reply, String>;

    /// 单次调用，`messages` 是本次请求的完整上下文（含历史）。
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
    /// 后端给出的结束原因，原样保留。
    pub finish_reason: Option<String>,
}

/// 把生成结果升格成上下文里的一条助手消息。
///
/// 转换只有一个出处：字段高度重叠，各调用方自己抄就会静默漏抄。
/// 边界规则是**消息只承载内容，调用元数据走事件**，所以 `usage` / `finish_reason`
/// 在这里显式丢掉。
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
