//! Harness 实现层。
//!
//! 契约（trait 与领域类型）在 `harness-api`；这里放具体实现：
//! provider 适配器（OpenAI、DeepSeek）、SSE 分帧、HTTP 与流式收发，以及上下文采集。
//!
//! 做成 lib + 薄 bin 的原因：实现要能被其他 crate 复用，也需要能被 `tests/` 下的
//! 集成测试从外部视角引用——纯 bin crate 两者都做不到。

pub mod context;
pub mod provider;
