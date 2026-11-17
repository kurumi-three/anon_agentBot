//! 生成模型的能力契约：一段上下文进、一条回复出。
//!
//! 转译（encode / decode）是契约的一部分：harness 内部只认识 [`Message`] 与 [`Reply`]，
//! 发出去的请求体形状由各后端自己决定，换后端只换一份 encode/decode。
//!
//! 两条纪律：
//! 1. **encode 是整请求级的** —— 拿到完整 `&[Message]` 与工具清单，配对校验、按位置编码
//!    都在请求级做；
//! 2. **不认识就拒绝** —— 出现本后端编码不了的字段时返回 [`Fatal::Unsupported`] 并点名字段，
//!    绝不静默丢弃（丢弃是无声的数据损坏）。

use crate::agent::Usage;
use crate::context::Message;
use crate::context::message::ToolCall;
use crate::model::Model;
use crate::tool::Tool;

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

/// 流式增量。
///
/// 高频数据：**不走事件总线**，由 [`LlmModel::stream`] 直接回调给调用方
/// （事件适合"一次性 fan-out + 可取消"，不适合每个 token 一次）。
///
/// # ⚠ 跨边界纪律
///
/// 它会以值的形式过 dylib 边界，**判别式是 ABI 的一部分**：变体增删/重排是破环变更，
/// 必须同批重建宿主与全部插件（开发阶段不递增 [`crate::ABI_VERSION`]，与
/// [`crate::model::ModelRef`] 同一条纪律）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Delta {
    /// 正文增量。
    Text(String),
    /// 推理内容增量（思考模式）。
    Reasoning(String),
}

/// 推理档位：取值与 DeepSeek 的 `reasoning_effort` 对齐。
///
/// 缺省 [`High`](Self::High)：既对齐 DeepSeek 服务端自己的默认（开思考、effort=high），
/// 也让"配置没写"与"服务端默认"这两件事不必靠猜。
///
/// 本类型在**契约层**且不引第三方依赖；配置解析要的 `Deserialize` 实现在 `chat` 里。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Reasoning {
    /// 关掉思考模式。
    Off,
    /// 低强度。
    Low,
    /// 高强度（默认）。
    #[default]
    High,
    /// 最高强度。
    Max,
}

impl Reasoning {
    /// 配置值 → 档位；大小写不敏感，额外认几个别名（`true` / `false`、`minimal` / `ultra` 等）。
    ///
    /// 别名只在这儿放宽：发出去的值永远是 [`Self::effort`] 的 `low` / `high` / `max`，
    /// 各家服务端看到的形状是固定的。
    pub fn parse(text: &str) -> Option<Self> {
        match text.trim().to_ascii_lowercase().as_str() {
            "off" | "none" | "disabled" | "false" | "0" => Some(Self::Off),
            "low" | "minimal" => Some(Self::Low),
            "high" | "medium" | "xhigh" | "true" | "1" => Some(Self::High),
            "max" | "ultra" => Some(Self::Max),
            _ => None,
        }
    }

    /// 是否打开思考模式；llama.cpp 这类只有开关的后端看它。
    pub const fn enabled(self) -> bool {
        !matches!(self, Self::Off)
    }

    /// 请求里的强度值；[`Off`](Self::Off) 没有强度（思考已关）。
    pub const fn effort(self) -> Option<&'static str> {
        match self {
            Self::Off => None,
            Self::Low => Some("low"),
            Self::High => Some("high"),
            Self::Max => Some("max"),
        }
    }

    /// 档位名（与配置值同形，日志、状态文字与参数面板用它）。
    pub const fn name(self) -> &'static str {
        match self {
            Self::Off => "off",
            Self::Low => "low",
            Self::High => "high",
            Self::Max => "max",
        }
    }

    /// 全部档位，按强度从弱到强（界面循环取值用）。
    pub const ALL: [Self; 4] = [Self::Off, Self::Low, Self::High, Self::Max];

    /// 在 [`Self::ALL`] 里挪一格（循环）；界面上 `←→` 改值走这里。
    pub fn cycle(self, step: isize) -> Self {
        let index = Self::ALL
            .iter()
            .position(|level| *level == self)
            .unwrap_or(Self::ALL.len() - 1);
        let next = (index as isize + step).rem_euclid(Self::ALL.len() as isize) as usize;

        Self::ALL[next]
    }
}

/// 生成后端的运行时可调参数。
///
/// 只有"参数在进程内状态里"的后端能改（[`crate::chat::Chat`] 装的远端后端）；
/// 托管权重、本地进程内模型、降级件不参与 —— [`LlmModel::options`] 返回 `None`。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct ModelOptions {
    /// 推理档位。
    pub reasoning: Reasoning,
    /// 输出上限（token）；`None` 交给服务端默认。
    pub max_tokens: Option<u32>,
}

/// 生成模型：一次调用换一条回复。身份（`name` / `ready` / `prewarm`）继承自 [`Model`]。
pub trait LlmModel: Model {
    /// 是否真的会调用远端/本地推理（降级件返回 `false`）。
    fn is_live(&self) -> bool;

    /// 这条路线收不收图片输入。
    ///
    /// 默认 `false`：降级件、本地文本后端、只声明文本的远端模型都不收；远端视觉模型由
    /// 装配方按配置声明（`params.images`）。请求编码与工具据此决定要不要带图。
    fn accepts_images(&self) -> bool {
        false
    }

    /// 运行时可调参数；不支持运行时调整的后端返回 `None`。
    ///
    /// 这是给界面用的能力自述：返回 `Some` 的后端承诺实现 [`configure`](Self::configure)，
    /// 参数面板据此决定要不要给出入口。
    fn options(&self) -> Option<ModelOptions> {
        None
    }

    /// 应用一组运行参数；不支持的取值返回 `false`（模型保持原样）。
    ///
    /// 返回 `true` 表示下一次请求就按新参数走。与 `accepts_images` 一样属于**追加能力**：
    /// 带默认实现，但仍占 vtable 槽位，`ABI_VERSION` 固定期间宿主与全部插件同批重建。
    fn configure(&self, _options: ModelOptions) -> bool {
        false
    }

    /// canonical 上下文 + 工具清单 → 本后端的实际请求体。
    ///
    /// 返回 `String`：各家请求形状差异极大，且本 crate 零第三方依赖，序列化由实现者自己做。
    /// 失败时必须说明是哪个 canonical 字段编码不了（[`Fatal::Unsupported`]）。
    ///
    /// `tools` 是本次可用的工具（空表表示不启用工具调用）。工具定义由实现者按自己的协议
    /// 拼进请求体 —— 契约层只提供 `name` / `description` / `parameters` 三个只读投影。
    fn encode(&self, messages: &[Message], tools: &[&'static dyn Tool]) -> Result<String, Fatal>;

    /// 本后端的实际响应体 → canonical 回复（含工具调用）。
    fn decode(&self, body: &str) -> Result<Reply, String>;

    /// 单次调用，`messages` 是本次请求的完整上下文（含历史）。
    fn complete(&self, messages: &[Message], tools: &[&'static dyn Tool]) -> Result<Reply, String>;

    /// 流式调用：增量经 `on_delta` 实时回调，返回与 [`complete`](Self::complete) 同形的最终结果。
    ///
    /// 默认实现退化成"一次性"：调用 [`complete`](Self::complete)，把整段正文作为一个
    /// [`Delta::Text`] 发出。支持 SSE 的后端（[`crate::chat::Chat`]）覆写它。
    ///
    /// 纪律：`on_delta` 只在**本调用内**有效，实现方不得保存它；
    /// 回调期间允许阻塞调用线程（界面侧自己决定怎么消费）。
    fn stream(
        &self,
        messages: &[Message],
        tools: &[&'static dyn Tool],
        on_delta: &mut dyn FnMut(Delta),
    ) -> Result<Reply, String> {
        let reply = self.complete(messages, tools)?;

        if !reply.text.is_empty() {
            on_delta(Delta::Text(reply.text.clone()));
        }

        Ok(reply)
    }
}

/// 一次生成调用的结果。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Reply {
    /// 助手正文；只请求工具时为空串。
    pub text: String,
    /// thinking 模式的推理内容（非思考模式为 `None`）。
    pub reasoning: Option<String>,
    /// 模型请求的工具调用；没有就是空表（工具调用与正文可以同时出现）。
    pub tool_calls: Vec<ToolCall>,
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
///
/// 带工具调用的回合 `content` 按协议可以是空：这时用 `None` 而不是空串，
/// 回传时序列化成 `content: null`（与 OpenAI 兼容协议的助手消息形状一致）。
impl From<Reply> for Message {
    fn from(reply: Reply) -> Self {
        let Reply {
            text,
            reasoning,
            tool_calls,
            usage: _,
            finish_reason: _,
        } = reply;

        let mut message = if tool_calls.is_empty() {
            Message::assistant(text)
        } else {
            let mut message = Message::assistant_tool_calls(tool_calls);
            message.content = if text.is_empty() { None } else { Some(text) };
            message
        };

        message.reasoning_content = reasoning;
        message
    }
}
