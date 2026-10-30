//! 插件侧的服务入口。
//!
//! **接口即 key**：注册传的是实现，查找传的是接口；换实现时使用方代码不改。
//! 两条路都走宿主能力表（[`register_service`](crate::abi::HostApi) /
//! [`get_service`](crate::abi::HostApi)），因为插件进程里宿主那份 `static` 是空副本。
//!
//! 宿主侧另有一套同名入口（`harness-core`），直连进程内的注册表 —— 宿主不是插件、
//! 没有能力表，这是两套入口存在的原因。

use crate::abi::{RawService, RawStr};
use crate::host;
use crate::priority::Priority;
use crate::service::ServiceInterface;

/// 注册一个服务实现。
///
/// 泛型参数是**接口类型**：`service::register::<dyn UserService>(&SIMPLE)`。
/// 把实现转成接口引用（unsize）必须发生在编译期，所以这里绕不开接口类型。
///
/// 返回 `false` 表示宿主未就绪（插件的 `plugin_entry` 尚未握手）。注册不会 panic。
///
/// # Examples
///
/// ```no_run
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
/// if !service::register::<dyn UserService>(&USERS) {
///     harness_api::host::log("用户服务注册失败：宿主未就绪");
/// }
/// ```
pub fn register<I: ?Sized + ServiceInterface>(service: &'static I) -> bool {
    let Some(host) = host::api() else {
        return false;
    };

    let key = I::NAME.to_string();
    let code = unsafe {
        (host.register_service)(
            RawStr::borrowed(key.as_bytes()),
            RawService::store(service),
            Priority::Normal as u32,
        )
    };

    code == 0
}

/// 按**接口**取服务 —— 接口类型就是 key。
///
/// 取回的是接口引用：不管注册进来的是哪个实现，调用都会分发到那个实现。
/// 接口未注册、或宿主未就绪时返回 `None`。
///
/// # Safety
///
/// 必须与**注册时使用的接口类型**一致：用别的类型查同一个接口名就是类型混淆（未定义行为），
/// 编译器无法检查。另外，提供方插件被 `dlclose` 之后句柄会悬垂 —— 当前注册表没有注销机制，
/// 不要在服务还可能被取用时卸载插件库。
///
/// # Examples
///
/// ```no_run
/// use harness_api::service::{self, ServiceInterface};
/// use harness_api::NamespacedKey;
/// # trait UserService { fn display_name(&self, id: &str) -> String; }
/// # impl ServiceInterface for dyn UserService + 'static {
/// #     const NAME: NamespacedKey = NamespacedKey::new("hello", "user");
/// # }
/// let text = match unsafe { service::get::<dyn UserService>() } {
///     Some(users) => users.display_name("42"),
///     None => "（用户服务不可用）".to_string(),
/// };
/// assert_eq!(text, "用户 42");
/// ```
pub unsafe fn get<I: ?Sized + ServiceInterface>() -> Option<&'static I> {
    let host = host::api()?;

    let key = I::NAME.to_string();
    let raw = unsafe { (host.get_service)(RawStr::borrowed(key.as_bytes())) };

    unsafe { raw.load::<I>() }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::NamespacedKey;

    trait Greeter: Send + Sync {
        fn greet(&self) -> &'static str;
    }

    impl ServiceInterface for dyn Greeter + 'static {
        const NAME: NamespacedKey = NamespacedKey::new("test", "greeter");
    }

    struct SimpleGreeter;

    impl Greeter for SimpleGreeter {
        fn greet(&self) -> &'static str {
            "你好"
        }
    }

    static GREETER: SimpleGreeter = SimpleGreeter;

    /// 普通进程里没有宿主能力表（宿主没调用 `plugin_entry`）：
    /// 注册必须**被拒**，而不是 panic 或假装成功。
    #[test]
    fn registering_without_a_host_is_refused() {
        assert!(!register::<dyn Greeter>(&GREETER));
        // 实现本身是好的：被拒的原因是"没有宿主"，不是服务坏了
        assert_eq!(GREETER.greet(), "你好");
    }

    /// 同一前提下查找返回 `None`：调用方据此走降级路径。
    #[test]
    fn looking_up_without_a_host_returns_nothing() {
        assert!(unsafe { get::<dyn Greeter>() }.is_none());
    }
}
