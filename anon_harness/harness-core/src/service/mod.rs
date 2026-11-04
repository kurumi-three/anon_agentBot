//! 宿主的服务模块：service 侧在进程内的门面。
//!
//! 表在 [`registry`]；插件侧经 [`PluginContext`](harness_api::plugin::PluginContext)
//! 携带的 [`ServiceManager`] 落到同一张表 ——
//! 宿主不是插件，所以这边直连进程内注册表。
//!
//! 职责边界：宿主**不提供**业务服务（没有默认实现），也**不调用**业务服务 ——
//! 服务全部由插件提供、插件之间互相取用，宿主只维护注册表并转发查找请求。

pub(crate) mod registry;

use harness_api::NamespacedKey;
use harness_api::Priority;
use harness_api::RawService;
use harness_api::plugin::ServiceManager;
use harness_api::service::ServiceInterface;

use self::registry::SERVICE_REGISTRY;

/// 服务管理器的宿主实现：直接落到进程内注册表。
///
/// 实例由入口（`main.rs`）构造并放进插件上下文 —— 本模块不持有全局上下文。
pub struct HostServiceManager;

impl ServiceManager for HostServiceManager {
    fn register(&self, key: NamespacedKey, service: RawService, priority: Priority) -> bool {
        SERVICE_REGISTRY
            .lock()
            .unwrap()
            .register(&key.to_string(), service, priority as u32)
    }

    fn get(&self, key: NamespacedKey) -> RawService {
        SERVICE_REGISTRY.lock().unwrap().get(&key.to_string())
    }
}

/// 宿主注册一个服务实现。
///
/// 插件侧注册走上下文那条路（`harness_api::service::register`），这里是宿主在进程内直连注册表。
#[allow(dead_code, reason = "宿主侧入口，留给宿主自身与后续机制验证使用")]
pub fn register<I: ?Sized + ServiceInterface>(service: &'static I) -> bool {
    let key = I::NAME.to_string();

    SERVICE_REGISTRY.lock().unwrap().register(
        &key,
        RawService::store(service),
        Priority::Normal as u32,
    )
}

/// 宿主取服务 —— 与插件侧同一套语义：**接口类型就是 key**。
///
/// ```text
/// let users = unsafe { service::get::<dyn UserService>() }.unwrap();
/// ```
///
/// # Safety
/// 必须与注册时的接口类型一致。
#[allow(dead_code, reason = "宿主侧入口，留给宿主自身与后续机制验证使用")]
pub unsafe fn get<I: ?Sized + ServiceInterface>() -> Option<&'static I> {
    let key = I::NAME.to_string();
    let raw = SERVICE_REGISTRY.lock().unwrap().get(&key);

    unsafe { raw.load::<I>() }
}

/// 已注册的服务 key（已排序），用于诊断与日志。
pub fn names() -> Vec<String> {
    SERVICE_REGISTRY.lock().unwrap().keys()
}
