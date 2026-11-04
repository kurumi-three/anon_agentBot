//! LLM agent 的上下文装配（尚未实现）。
//!
//! 这里将放**对话上下文**层面的处理：窗口预算、裁剪、压缩与遗忘。
//! 消息类型与 `History` 在 `harness_api::context`，本模块负责把它们装配成一次请求。
//!
//! 注意别与插件运行时上下文混淆：那是 `harness_api::plugin::PluginContext`，
//! 由 `main.rs` 构造并随生命周期传给插件，不属于本模块。
