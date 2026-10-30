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

use crate::provider::chat::presets;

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
            println!("[宿主] provider 覆盖注册：{kind}");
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

#[cfg(test)]
mod tests {
    use harness_api::model::ModelRef;
    use harness_api::provider::{LoadError, LoadSpec};

    use super::*;

    /// 插件风格的假提供商：只声明 kind，不装载任何东西。
    struct FakeProvider;

    impl Provider for FakeProvider {
        fn kind(&self) -> &'static str {
            "fake"
        }

        fn load(&self, _spec: &LoadSpec) -> Result<ModelRef, LoadError> {
            Err(LoadError::Backend {
                kind: "fake".to_string(),
                reason: "假提供商只用于注册表测试".to_string(),
            })
        }
    }

    static FAKE: FakeProvider = FakeProvider;

    /// 与内置 `deepseek` 同名的假提供商：用来验证"覆盖内置件"这条路径。
    struct ShadowDeepSeekProvider;

    impl Provider for ShadowDeepSeekProvider {
        fn kind(&self) -> &'static str {
            "deepseek"
        }

        fn load(&self, _spec: &LoadSpec) -> Result<ModelRef, LoadError> {
            Err(LoadError::Backend {
                kind: "deepseek".to_string(),
                reason: "被接替的替身".to_string(),
            })
        }
    }

    static SHADOW_DEEPSEEK: ShadowDeepSeekProvider = ShadowDeepSeekProvider;

    #[test]
    fn builtins_are_registered() {
        let registry = DefaultProviderRegistry::with_builtins();

        assert!(registry.get("deepseek").is_some());
        assert!(registry.get("nobody").is_none());
    }

    #[test]
    fn kinds_are_sorted_for_diagnostics() {
        let registry = DefaultProviderRegistry::with_builtins();
        registry.register(&FAKE);

        // 不断言内置件的固定清单：`--features jev` 会多一个，写死就会让那种构建变红
        let kinds = registry.kinds();

        assert!(kinds.contains(&"deepseek".to_string()), "{kinds:?}");
        assert!(kinds.contains(&"fake".to_string()), "{kinds:?}");
        assert!(
            kinds.windows(2).all(|pair| pair[0] <= pair[1]),
            "诊断列表应当有序：{kinds:?}"
        );
    }

    #[test]
    fn a_new_kind_reports_inserted() {
        let registry = DefaultProviderRegistry::new();

        assert!(registry.register(&FAKE), "新 kind 应当算新增");
        assert_eq!(registry.get("fake").map(Provider::kind), Some("fake"));
    }

    #[test]
    fn registering_the_same_kind_replaces_and_reports_it() {
        let registry = DefaultProviderRegistry::with_builtins();
        let before = registry.kinds().len();

        // 同 kind 覆盖：返回 false 让调用方知道"接替了谁"
        assert!(!registry.register(&SHADOW_DEEPSEEK), "同 kind 应当算覆盖");
        assert_eq!(registry.kinds().len(), before, "覆盖不增加条目数");
    }

    #[test]
    fn the_registry_round_trips_through_the_service_table() {
        // 用局部注册表，避免多个测试并发写宿主那份全局表
        static LOCAL: LazyLock<DefaultProviderRegistry> =
            LazyLock::new(DefaultProviderRegistry::new);

        let mut registry = crate::service::registry::ServiceRegistry::new();
        let key =
            <dyn ProviderRegistry as harness_api::service::ServiceInterface>::NAME.to_string();

        assert!(registry.register(
            &key,
            harness_api::RawService::store::<dyn ProviderRegistry>(&*LOCAL),
            2
        ));

        let round_tripped = unsafe { registry.get(&key).load::<dyn ProviderRegistry>() }
            .expect("类型擦除往返后应当取回注册表");

        assert!(round_tripped.get("deepseek").is_none(), "局部表是空的");
        assert!(round_tripped.register(&FAKE));
        assert_eq!(round_tripped.kinds(), vec!["fake"]);
    }

    /// 假提供商不该被误用：装载必须明确失败，而不是返回一个空模型。
    #[test]
    fn a_provider_that_cannot_load_reports_a_reason() {
        let spec = LoadSpec {
            dir: None,
            params: String::new(),
        };
        let error = FAKE.load(&spec).expect_err("假提供商装不出东西");

        assert!(matches!(error, LoadError::Backend { .. }));
    }
}
