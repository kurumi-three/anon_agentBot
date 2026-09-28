//! provider 实现。
//!
//! 契约（trait 与领域类型）在 `harness-api`；这里放**具体实现**：每个提供方一个模块，
//! 负责把自家协议翻译成契约里的分片词汇。接入新提供方时在这里新增模块，
//! 并实现 [`harness_api::ChatProvider`]。
//!
//! 模块划分：
//!
//! - `openai/`：OpenAI 兼容协议适配器。线格式（`wire.rs`）、类型翻译（`translate.rs`）、
//!   适配器本体（`mod.rs`）三者分开，改协议细节不会碰到收发逻辑。
//! - `deepseek.rs`：DeepSeek 预设，直接复用 `openai/`——同一份实现服务多个提供方。
//! - `sse.rs`：SSE 分帧。它是**传输协议**而不是提供方逻辑，所以与 `openai/` 平级：
//!   Anthropic 适配器、将来的 stdio JSON-RPC 传输都要用它。若再出现第二类传输，
//!   应把它提升为独立的 `transport/` 模块。

pub mod sse;

pub mod deepseek;
pub mod openai;
