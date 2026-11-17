//! 对话消息：harness 的中立格式（字段与 OpenAI 兼容协议对齐）。
//!
//! 不是任何后端的 wire 结构：翻成自家协议形状是各 `LlmModel` 实现的责任。
//! 三条约定：`tool_calls[].function.arguments` 保持原始 JSON 字符串、流出期间不解析；
//! thinking 模式下 `reasoning_content` 随助手回合保留，带工具时必须回传；
//! 图片挂在它所属的消息上（工具结果或用户输入），由编码器决定怎么塞进请求。

use std::sync::Arc;

/// 消息角色。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Role {
    System,
    User,
    Assistant,
    Tool,
}

impl Role {
    /// 协议里的角色名。
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::System => "system",
            Self::User => "user",
            Self::Assistant => "assistant",
            Self::Tool => "tool",
        }
    }
}

/// 图片媒体类型：本进程支持的四种栅格格式。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum ImageMediaType {
    /// PNG。
    Png,
    /// JPEG。
    Jpeg,
    /// WebP。
    Webp,
    /// GIF。
    Gif,
}

impl ImageMediaType {
    /// MIME 类型（data URL 与模型协议用）。
    pub const fn mime(self) -> &'static str {
        match self {
            Self::Png => "image/png",
            Self::Jpeg => "image/jpeg",
            Self::Webp => "image/webp",
            Self::Gif => "image/gif",
        }
    }
}

/// 一张随消息进入模型的图片。
///
/// `Arc<[u8]>` 让上下文快照的克隆不复制图片字节；`label` 是给模型看的名字
/// （通常是文件名），编码器会把它写进图片说明。
#[derive(Clone, PartialEq, Eq)]
pub struct ImagePart {
    /// 媒体类型。
    pub media_type: ImageMediaType,
    /// 原始图片字节。
    pub data: Arc<[u8]>,
    /// 给模型看的名字（可选）。
    pub label: Option<String>,
}

impl ImagePart {
    /// 用原始字节构造。
    pub fn new(media_type: ImageMediaType, data: Vec<u8>) -> Self {
        Self {
            media_type,
            data: Arc::from(data),
            label: None,
        }
    }

    /// 补上给模型看的名字。
    pub fn with_label(mut self, label: impl Into<String>) -> Self {
        self.label = Some(label.into());

        self
    }
}

impl std::fmt::Debug for ImagePart {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter
            .debug_struct("ImagePart")
            .field("media_type", &self.media_type)
            .field("bytes", &self.data.len())
            .field("label", &self.label)
            .finish()
    }
}

/// 一条消息。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Message {
    /// 角色。
    pub role: Role,
    /// 正文；assistant 只发起工具调用时可以为空。
    pub content: Option<String>,
    /// 随消息进入模型的图片（tool / user 消息可以带；assistant / system 不带）。
    pub images: Vec<ImagePart>,
    /// 可选的参与者名字。
    ///
    /// **当前是保留位**：canonical 层没有任何生产者或消费者，而 DeepSeek 客户端
    /// 不发送它 —— 带上会被当成无法编码的字段而整轮失败。给它找到真实用途，或者删掉。
    pub name: Option<String>,
    /// thinking 模式的推理内容（assistant 专有）。
    pub reasoning_content: Option<String>,
    /// 模型发起的工具调用（assistant 专有）。
    pub tool_calls: Vec<ToolCall>,
    /// 本次工具结果回应的调用 id（tool 专有），与 [`ToolCall::id`] 配对。
    pub tool_call_id: Option<String>,
}

impl Message {
    /// 系统提示。
    pub fn system(content: impl Into<String>) -> Self {
        Self::text(Role::System, content)
    }

    /// 用户消息。
    pub fn user(content: impl Into<String>) -> Self {
        Self::text(Role::User, content)
    }

    /// 助手的普通回答。
    pub fn assistant(content: impl Into<String>) -> Self {
        Self::text(Role::Assistant, content)
    }

    /// 助手发起的工具调用回合（正文与推理内容由调用方按需补充）。
    pub fn assistant_tool_calls(tool_calls: Vec<ToolCall>) -> Self {
        Self {
            role: Role::Assistant,
            content: None,
            images: Vec::new(),
            name: None,
            reasoning_content: None,
            tool_calls,
            tool_call_id: None,
        }
    }

    /// 工具执行结果。
    pub fn tool(tool_call_id: impl Into<String>, content: impl Into<String>) -> Self {
        Self::tool_with_images(tool_call_id, content, Vec::new())
    }

    /// 带图片的工具执行结果。
    pub fn tool_with_images(
        tool_call_id: impl Into<String>,
        content: impl Into<String>,
        images: Vec<ImagePart>,
    ) -> Self {
        Self {
            role: Role::Tool,
            content: Some(content.into()),
            images,
            name: None,
            reasoning_content: None,
            tool_calls: Vec::new(),
            tool_call_id: Some(tool_call_id.into()),
        }
    }

    /// 带图片的用户消息（例如用户粘贴的图片）。
    pub fn user_with_images(content: impl Into<String>, images: Vec<ImagePart>) -> Self {
        let mut message = Self::text(Role::User, content);
        message.images = images;

        message
    }

    /// 正文是否非空（只调工具的助手回合就是空的）。
    pub fn has_content(&self) -> bool {
        self.content
            .as_ref()
            .is_some_and(|content| !content.trim().is_empty())
    }

    /// 是否是工具调用回合。
    pub fn is_tool_call(&self) -> bool {
        !self.tool_calls.is_empty()
    }

    fn text(role: Role, content: impl Into<String>) -> Self {
        Self {
            role,
            content: Some(content.into()),
            images: Vec::new(),
            name: None,
            reasoning_content: None,
            tool_calls: Vec::new(),
            tool_call_id: None,
        }
    }
}

/// 一次工具调用。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ToolCall {
    /// 调用 id：后续 tool 消息用它配对。
    pub id: String,
    /// 被调用的函数。
    pub function: FunctionCall,
}

impl ToolCall {
    pub fn new(
        id: impl Into<String>,
        name: impl Into<String>,
        arguments: impl Into<String>,
    ) -> Self {
        Self {
            id: id.into(),
            function: FunctionCall::new(name, arguments),
        }
    }
}

/// 函数调用：函数名 + 原始 JSON 参数。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FunctionCall {
    /// 函数名。
    pub name: String,
    /// 原始 JSON 字符串，不做解析。
    pub arguments: String,
}

impl FunctionCall {
    pub fn new(name: impl Into<String>, arguments: impl Into<String>) -> Self {
        Self {
            name: name.into(),
            arguments: arguments.into(),
        }
    }
}
