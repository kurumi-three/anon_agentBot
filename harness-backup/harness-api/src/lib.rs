//! Harness 契约层。
//!
//! 这一层只有**类型与接口**，没有实现，也不依赖 HTTP / 异步运行时：
//!
//! - [`message`] / [`tool`] / [`usage`]：请求与响应用到的领域类型；
//! - [`context`]：上下文服务契约（[`ContextService`]）与扩展点
//!   （[`ContextSource`]、[`ToolSource`]），插件实现它们即可参与上下文装配；
//! - [`service`]：服务容器（[`Services`]）与槽位映射（[`ServiceSlot`]），
//!   默认实现由 `harness-core` 注册、插件可替换。
//!
//! 实现放在 `harness-core`；契约层不反向依赖实现。

pub mod context;
pub mod message;
pub mod service;
pub mod tool;
pub mod usage;
pub mod plugin;
pub mod asd;

pub use context::{ContextBuilder, ContextFragment, ContextService, ContextSource, ToolSource};
pub use message::{Message, Role};
pub use service::{Service, ServiceError, ServiceSlot, Services};
pub use tool::{FunctionCall, Tool, ToolCall, ToolFunction, ToolKind};
pub use usage::Usage;
