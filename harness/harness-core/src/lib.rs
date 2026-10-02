//! Harness 实现层。
//!
//! 契约（领域类型、上下文服务契约、服务容器）在 `harness-api`；这里放具体实现：
//!
//! - [`provider`]：DeepSeek Chat Completions 客户端（请求、SSE 分片、回合累积）；
//! - [`context`]：上下文服务的默认实现（[`DefaultContext`]）与内置来源。

pub mod context;
pub mod provider;

use std::sync::Arc;

use harness_api::{ContextService, Services};

use crate::context::DefaultContext;

/// 默认服务装配：注册本 crate 提供的默认上下文服务。
///
/// 插件拿到 [`Services`] 后，可以用 `services.set::<dyn ContextService>(...)` 换成自己的实现，
/// 整体替换默认的上下文管理。
pub fn default_services() -> Services {
    let mut services = Services::new();
    services.set::<dyn ContextService>(Arc::new(DefaultContext::new()));
    services
}
