//! 服务模块：插件之间互相取用的能力（接口即 key，实现类型不进表）。

pub mod plugin;

pub use plugin::{get, register};

use crate::NamespacedKey;

/// 服务接口的身份，由接口类型自己实现（`impl ServiceInterface for dyn XxxService`）。
///
/// 同一个接口的不同实现共享同一个 key：谁在位由注册顺序与优先级决定。
///
/// # Examples
///
/// ```text
/// use harness_api::service::ServiceInterface;
/// use harness_api::NamespacedKey;
///
/// trait UserService {
///     fn display_name(&self, id: &str) -> String;
/// }
///
/// impl ServiceInterface for dyn UserService + 'static {
///     const NAME: NamespacedKey = NamespacedKey::new("hello", "user");
/// }
///
/// assert_eq!(<dyn UserService as ServiceInterface>::NAME.name(), "user");
/// ```
pub trait ServiceInterface {
    /// 身份：命名空间 + 接口名。
    const NAME: NamespacedKey;
}
