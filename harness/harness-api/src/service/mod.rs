//! 服务模块：注册、查找，以及跟宿主打交道的底层。
//!
//! 插件作者只需要这个模块：
//!
//! - `service::register::<dyn XxxService>(&IMPL)` / `register_with(..., priority)`
//! - `service::get::<dyn XxxService>()`
//! - `service::log("...")`
//!
//! `host` 是内部实现（跟宿主能力表打交道），不对外暴露。

mod host;

pub use host::log;

#[doc(hidden)]
pub use host::set_host;

use crate::abi::{RawService, RawStr};
use crate::priority::Priority;

use self::host::api;

/// 服务接口的身份：**由接口类型自己实现**，接口名既是注册也是查找的 key。
///
/// 实现类型（`SimpleUserService`）不需要实现任何东西 —— 它只负责 `impl UserService`。
/// 接口名挂在 `dyn` 类型上，是因为 Rust 的 trait 关联常量不能用于 trait object（E0038）：
///
/// ```ignore
/// pub trait UserService {
///     fn display_name(&self, id: &str) -> String;
/// }
///
/// impl ServiceInterface for dyn UserService + 'static {
///     const NAME: &'static str = "example:user";
/// }
/// ```
pub trait ServiceInterface {
    /// 服务接口名：注册和查找都用它，建议带命名空间（如 `example:user`）。
    const NAME: &'static str;
}

/// 注册一个服务实现（默认优先级）。
///
/// 泛型参数是**接口类型**：`service::register::<dyn UserService>(&SIMPLE)`。
/// 把实现转成接口引用（unsize）必须发生在编译期，所以这里绕不开接口类型。
pub fn register<I: ?Sized + ServiceInterface>(service: &'static I) -> bool {
    register_with(service, Priority::Normal)
}

/// 用指定优先级注册一个服务实现。
///
/// 同名接口时，优先级高的接替优先级低的；返回 `false` 表示被拒绝。
pub fn register_with<I: ?Sized + ServiceInterface>(
    service: &'static I,
    priority: Priority,
) -> bool {
    let Some(host) = api() else {
        return false;
    };

    let code = unsafe {
        (host.register_service)(
            RawStr::borrowed(I::NAME.as_bytes()),
            RawService::store(service),
            priority as u32,
        )
    };

    code == 0
}

/// 按**接口**取服务 —— 接口类型就是 key。
///
/// ```ignore
/// let users = unsafe { service::get::<dyn UserService>() }.unwrap();
/// users.display_name("42");
/// ```
///
/// 取回的是接口引用：不管注册进来的是哪个实现，调用都会分发到那个实现。
///
/// # Safety
/// 必须与注册时的接口类型一致；用别的类型查同一个接口名就是类型混淆。
pub unsafe fn get<I: ?Sized + ServiceInterface>() -> Option<&'static I> {
    let host = api()?;
    let raw = unsafe { (host.get_service)(RawStr::borrowed(I::NAME.as_bytes())) };

    unsafe { raw.load::<I>() }
}
