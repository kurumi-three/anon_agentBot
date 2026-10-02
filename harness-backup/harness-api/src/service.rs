//! 服务容器。
//!
//! 容器对所有服务提供同一组泛型接口，泛型参数就是**服务 trait 本身**：
//!
//! ```ignore
//! services.set::<dyn ContextService>(Arc::new(ctx));
//! let context = services.get::<dyn ContextService>()?;
//! services.has::<dyn ContextService>();
//! services.remove::<dyn ContextService>();
//! ```
//!
//! ## 为什么不能像 Java 那样
//!
//! Java 的 `Map<Class<?>, Service>` 能按接口取回，是因为它有运行期 Class 对象、
//! 且支持接口间的向下转型。Rust 两者都没有：`Any::downcast` 只支持 `Sized` 类型，
//! `Arc<dyn Service>` 无法还原成 `Arc<dyn ContextService>`。
//!
//! 所以容器必须为每个服务保留一个**具体类型的槽位**，并知道「哪个 trait 对应哪个槽位」。
//! [`ServiceSlot`] 就是这个映射：由服务 trait 的作者为 `dyn XxxService` 实现一次，
//! 调用方看到的仍然是干净的 `set` / `get` / `has` / `remove`。
//!
//! 新增一个服务需要三步：定义服务 trait、给 [`Services`] 加字段、为 `dyn XxxService`
//! 实现 [`ServiceSlot`]。

use std::sync::Arc;

use crate::context::ContextService;

/// 所有服务的公共标记。
///
/// 服务之间没有共同方法，这个 trait 只用来表达「它是一个服务」并统一约束。
/// 由于 `Service: Send + Sync + 'static`，容器里的服务天然可跨线程共享。
///
/// 它也是将来做「遍历所有服务」的抓手：`ContextService: Service`，所以
/// `Arc<dyn ContextService>` 可以向上转型成 `Arc<dyn Service>`。
pub trait Service: Send + Sync + 'static {}

/// 取用服务失败。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ServiceError {
    service: &'static str,
}

impl ServiceError {
    /// 构造一个「服务缺失」错误。
    pub fn missing(service: &'static str) -> Self {
        Self { service }
    }

    /// 缺失的服务名。
    pub fn service(&self) -> &'static str {
        self.service
    }
}

impl std::fmt::Display for ServiceError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "服务未注册：{}", self.service)
    }
}

impl std::error::Error for ServiceError {}

/// 服务槽位：把「服务 trait」映射到「容器里的存储位置」。
///
/// 由服务 trait 的作者为 `dyn XxxService` 实现，所以 `Self` 通常是 `?Sized` 的
/// trait object 类型。使用方不需要关心它，只把它当作 [`Services`] 的约束。
pub trait ServiceSlot {
    /// 服务名，用于错误信息与日志。
    const NAME: &'static str;

    #[doc(hidden)]
    fn slot(services: &Services) -> &Option<Arc<Self>>;

    #[doc(hidden)]
    fn slot_mut(services: &mut Services) -> &mut Option<Arc<Self>>;
}

/// 上下文服务的槽位映射。
///
/// 放在这里而不是 `context` 模块，是因为它要访问 [`Services`] 的私有字段。
impl ServiceSlot for dyn ContextService {
    const NAME: &'static str = "context";

    fn slot(services: &Services) -> &Option<Arc<dyn ContextService>> {
        &services.context
    }

    fn slot_mut(services: &mut Services) -> &mut Option<Arc<dyn ContextService>> {
        &mut services.context
    }
}

/// 服务容器。
///
/// 每个服务占一个槽位：默认实现由 `harness-core` 注册，插件可以整体替换。
/// 后注册者覆盖先注册者，被替换的旧实例由 `set` 返回。
#[derive(Default, Clone)]
pub struct Services {
    context: Option<Arc<dyn ContextService>>,
}

impl Services {
    pub fn new() -> Self {
        Self::default()
    }

    /// 注册或替换服务，返回被替换的旧实例。
    pub fn set<S: ServiceSlot + ?Sized>(&mut self, service: Arc<S>) -> Option<Arc<S>> {
        S::slot_mut(self).replace(service)
    }

    /// 取用服务；未注册时返回 [`ServiceError`]。
    pub fn get<S: ServiceSlot + ?Sized>(&self) -> Result<Arc<S>, ServiceError> {
        S::slot(self)
            .clone()
            .ok_or_else(|| ServiceError::missing(S::NAME))
    }

    /// 是否已注册该服务。
    pub fn has<S: ServiceSlot + ?Sized>(&self) -> bool {
        S::slot(self).is_some()
    }

    /// 卸载服务，返回被移除的实例。
    pub fn remove<S: ServiceSlot + ?Sized>(&mut self) -> Option<Arc<S>> {
        S::slot_mut(self).take()
    }
}
