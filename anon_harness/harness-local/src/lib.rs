//! 本地进程内模型：把权重目录装成三类能力，**不经 llama-server、不经 HTTP**。
//!
//! 与 `harness_api::chat`（远端 OpenAI 兼容基座）并列，是本地推理那一半：
//! 同样只实现契约，只被提供商容器登记。
//!
//! # 三个模型
//!
//! | 模块 | 模型 | 能力 | 权重 |
//! | --- | --- | --- | --- |
//! | [`bge`] | bge-small-zh-v1.5 | [`Embedding`](harness_api::model::Embedding) | safetensors（BERT） |
//! | [`laya`] | Laya | [`DecisionModel`](harness_api::model::DecisionModel) | safetensors（ModernBERT + 决策头） |
//! | [`qwen3`] | Qwen3-0.6B | [`LlmModel`](harness_api::model::LlmModel) | GGUF（量化） |
//!
//! # 两条共用设施
//!
//! [`state`]：一次加载、多次取用的异步槽位 —— 权重是 GB 级，`load` 不能同步等它。
//! [`weights`]：模型目录的文件校验 —— "目录里缺文件"要在装配期就说清楚。
//!
//! # 加一种本地模型
//!
//! 复制一个现有模块的形状：`Provider::load` 只校验目录并返回空壳，
//! `Model::prewarm` 在后台加载权重，推理方法在未就绪时返回 `None` / 错误。
//! 架构被 candle 覆盖时（BERT / ModernBERT / Qwen3 家族），连前向都不用写。

pub mod bge;
pub mod laya;
pub mod qwen3;

mod state;
mod weights;

pub use bge::PROVIDER as BGE_PROVIDER;
pub use laya::PROVIDER as LAYA_PROVIDER;
pub use qwen3::PROVIDER as QWEN3_PROVIDER;
