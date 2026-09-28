//! Harness 契约层：面向开发者的模型接入层。
//!
//! 这一层提供与协议无关的领域类型（消息、工具、流式分片）、provider 抽象与内置适配器。
//! 上层（`harness-core`）只通过这里的 trait 调用模型能力，不直接接触任何 HTTP 细节。
//!
//! 设计基线来自 DeepSeek Harness 的 LLM 层：**逻辑约定与提供方无关，适配器拥有协议**。
//! 因此任何第三方库的类型都不得出现在本 crate 的公共 API 上——换提供方不应波及上层。

pub mod assembler;
pub mod error;
pub mod message;
pub mod provider;
pub mod providers;
pub mod stream;
pub mod tool;

pub use assembler::{AssistantTurn, BlockAssembler, collect_turn};
pub use error::{ProviderError, classify_status};
pub use message::{Message, Role};
pub use provider::{ChatProvider, ChatRequest, ModelSpec, ProviderRegistry, ReasoningEffort};
pub use stream::{ChatStream, FinishReason, StreamChunk, Usage};
pub use tool::{ToolCall, ToolResult, ToolSpec};

/// 模块标识，供宿主在启动握手时确认 harness 可用。
pub const MODULE_NAME: &str = "harness-api";

/// 与宿主之间的协议版本；契约定型前保持 0。
pub const PROTOCOL_VERSION: u32 = 0;
