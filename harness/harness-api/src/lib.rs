//! Harness 契约层：只有抽象，没有实现。
//!
//! 这一层定义与协议无关的领域类型（消息、工具、流式分片）、provider 抽象与失败分类。
//! **实现一律不在这里**：具体提供方（OpenAI、DeepSeek 等）由 `harness-core` 提供，
//! 因此本 crate 不依赖任何 HTTP / TLS 库——换提供方或换传输方式都不会波及契约。
//!
//! 设计基线来自 DeepSeek Harness 的 LLM 层：**逻辑约定与提供方无关，适配器拥有协议**。

pub mod assembler;
pub mod compaction;
pub mod context;
pub mod error;
pub mod message;
pub mod provider;
pub mod stream;
pub mod tool;

pub use assembler::{AssistantTurn, BlockAssembler, collect_turn};
pub use compaction::{TokenBudget, WindowState};
pub use context::{ContextBundle, ContextSection, ContextSource, Priority};
pub use error::{ProviderError, classify_status};
pub use message::{Message, Role};
pub use provider::{ChatProvider, ChatRequest, ModelSpec, ProviderRegistry, ReasoningEffort};
pub use stream::{ChatStream, FinishReason, StreamChunk, Usage};
pub use tool::{ToolCall, ToolResult, ToolSpec};

/// 模块标识，供宿主在启动握手时确认 harness 可用。
pub const MODULE_NAME: &str = "harness-api";

/// 与宿主之间的协议版本；契约定型前保持 0。
pub const PROTOCOL_VERSION: u32 = 0;
