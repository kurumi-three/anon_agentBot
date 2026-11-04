//! 提供商注册表的默认实现（服务身份 `harness:provider`）。
//!
//! 契约在 [`harness_api::provider`]，这里只放实现 —— 与 `harness-core/src/model` 对
//! `ModelService`、`harness-core/src/event` 对 `EventService` 的分工完全同构。
//!
//! 表语义与启动代理表一致：**key 是名字（`kind`），同名覆盖** —— 一种 `kind` 同时只有一个
//! 提供商在位。区别只在身份来源：提供商的 `kind` 由 [`Provider::kind`] 自带，不需要单独的身份 trait。
//!
//! 插件注册与内置同名的 `kind` 即接替内置件；**覆盖会打印出来**，
//! 否则"谁在位"就由注册顺序默默决定了。

use std::collections::HashMap;
use std::sync::{LazyLock, Mutex};

use harness_api::provider::{Provider, ProviderRegistry};

use harness_api::chat::presets;

/// 不依赖重后端的提供商：本地 llama.cpp（std + ureq，无额外依赖）。
static BASE_PROVIDERS: &[&dyn Provider] = &[&crate::provider::llama::PROVIDER];

/// 重依赖后端：`--features jev` 才编译（依赖很重，见 `Cargo.toml`）。
#[cfg(feature = "jev")]
static EXTRA_PROVIDERS: &[&dyn Provider] = &[&crate::provider::jev::JevProvider];

/// 未开启 jev 时没有额外提供商。
#[cfg(not(feature = "jev"))]
static EXTRA_PROVIDERS: &[&dyn Provider] = &[];

/// 宿主注册进服务表的实例。
pub static PROVIDER_REGISTRY: LazyLock<DefaultProviderRegistry> =
    LazyLock::new(DefaultProviderRegistry::with_builtins);

/// 按 `kind` 登记提供商的默认实现。
pub struct DefaultProviderRegistry {
    providers: Mutex<HashMap<String, &'static dyn Provider>>,
}

impl DefaultProviderRegistry {
    /// 一张空表（测试与"只要插件提供商"的场景用它）。
    pub fn new() -> Self {
        Self {
            providers: Mutex::new(HashMap::new()),
        }
    }

    /// 预置宿主内置提供商：预设表（一行一个服务商）+ 重依赖后端。
    ///
    /// 预设列表是**单点维护**的：加一家服务商只改 `presets::PRESETS`，
    /// 这里不必再列一遍（列两遍必然漏一处）。
    pub fn with_builtins() -> Self {
        let registry = Self::new();

        for preset in presets::PRESETS {
            registry.register(*preset);
        }

        for provider in BASE_PROVIDERS.iter().chain(EXTRA_PROVIDERS) {
            registry.register(*provider);
        }

        registry
    }
}

impl Default for DefaultProviderRegistry {
    fn default() -> Self {
        Self::new()
    }
}

impl ProviderRegistry for DefaultProviderRegistry {
    fn register(&self, provider: &'static dyn Provider) -> bool {
        let kind = provider.kind();
        let inserted = self
            .providers
            .lock()
            .unwrap()
            .insert(kind.to_string(), provider)
            .is_none();

        // 覆盖必须看得见：否则"哪个实现在位"由注册顺序默默决定
        if !inserted {
            log::info!(target: "provider", "覆盖注册：{kind}");
        }

        inserted
    }

    fn get(&self, kind: &str) -> Option<&'static dyn Provider> {
        self.providers.lock().unwrap().get(kind).copied()
    }

    fn kinds(&self) -> Vec<String> {
        let mut kinds: Vec<String> = self.providers.lock().unwrap().keys().cloned().collect();

        kinds.sort();
        kinds
    }
}
