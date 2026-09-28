//! 内置 provider 适配器。
//!
//! 每个适配器只做一件事：把自家协议翻译成本 crate 的领域类型与分片词汇。
//! 需要接入新提供方时，在这里新增一个模块并在 [`crate::provider::ChatProvider`] 上实现。

pub mod openai_compat;

pub use openai_compat::{DEEPSEEK_BASE_URL, OpenAiCompatConfig, OpenAiCompatProvider};
