//! 插件侧的服务入口：接口即 key（注册传实现、查找传接口）。
//!
//! 两条路都走 [`PluginContext`] 携带的服务管理器 —— 插件进程里没有共享的全局表。
//! 泛型（`register::<dyn I>`）只留在这一层：它先算 `I::NAME`、把实现擦成句柄，
//! 再把非泛型的活交给 [`ServiceManager`](crate::plugin::ServiceManager)。

use crate::abi::RawService;
use crate::plugin::PluginContext;
use crate::priority::Priority;
use crate::service::ServiceInterface;

/// 注册一个服务实现。泛型参数是**接口类型**：`service::register::<dyn UserService>(context, &SIMPLE)`
/// —— unsize 必须发生在编译期，绕不开它。
///
/// 返回 `false` 表示注册被拒（同名已有更高/同优先级实现先到，或宿主拒绝）。
///
/// # Examples
///
/// ```text
/// use harness_api::service::{self, ServiceInterface};
/// use harness_api::NamespacedKey;
/// # trait UserService { fn display_name(&self, id: &str) -> String; }
/// # impl ServiceInterface for dyn UserService + 'static {
/// #     const NAME: NamespacedKey = NamespacedKey::new("hello", "user");
/// # }
/// # struct SimpleUsers;
/// # impl UserService for SimpleUsers {
/// #     fn display_name(&self, id: &str) -> String { format!("用户 {id}") }
/// # }
/// # static USERS: SimpleUsers = SimpleUsers;
/// if !service::register::<dyn UserService>(context, &USERS) {
///     context.log(harness_api::LogLevel::Error, "用户服务注册失败");
/// }
/// ```
pub fn register<I: ?Sized + ServiceInterface>(
    context: &PluginContext,
    service: &'static I,
) -> bool {
    context
        .services()
        .register(I::NAME, RawService::store(service), Priority::Normal)
}

/// 按**接口**取服务 —— 接口类型就是 key；未注册时返回 `None`。
///
/// # Safety
///
/// 必须与注册时使用的接口类型一致：用别的类型查同一个接口名就是类型混淆（UB）。
/// 另外提供方插件被 `dlclose` 后句柄会悬垂 —— 注册表没有注销机制，
/// 不要在服务还可能被取用时卸载插件库。
///
/// # Examples
///
/// ```text
/// use harness_api::service::{self, ServiceInterface};
/// use harness_api::NamespacedKey;
/// # trait UserService { fn display_name(&self, id: &str) -> String; }
/// # impl ServiceInterface for dyn UserService + 'static {
/// #     const NAME: NamespacedKey = NamespacedKey::new("hello", "user");
/// # }
/// let text = match unsafe { service::get::<dyn UserService>(context) } {
///     Some(users) => users.display_name("42"),
///     None => "（用户服务不可用）".to_string(),
/// };
/// assert_eq!(text, "用户 42");
/// ```
pub unsafe fn get<I: ?Sized + ServiceInterface>(context: &PluginContext) -> Option<&'static I> {
    let raw = context.services().get(I::NAME);

    unsafe { raw.load::<I>() }
}
