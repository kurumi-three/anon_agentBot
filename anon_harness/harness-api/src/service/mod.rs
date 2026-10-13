//! 服务模块：**插件之间互相取用**的能力。
//!
//! **接口即 key**：插件把「实现」注册进来，使用方按「接口」取用，换实现时使用方代码不用改。
//! 服务全部由插件提供、插件之间互相取用；宿主只维护注册表并转发查找请求
//! （完整参考见仓库 `docs/service-api.md`）。
//!
//! 接口身份是 [`NamespacedKey`]（命名空间 + 接口名）：两个插件都叫 `greeter` 也不会互相顶替。
//! 这一点与 `proxy` 刻意相反 —— 启动代理是全局唯一的，命名空间在那边只作来源标注。
//!
//! # 文件分工
//!
//! - 本文件：契约（[`ServiceInterface`] 身份 trait）；
//! - [`plugin`](crate::service::plugin)：插件侧入口（`register` / `get`），经宿主能力表落到宿主的表里。

pub mod plugin;

pub use plugin::{get, register};

use crate::NamespacedKey;

/// 服务接口的身份：**由接口类型自己实现**（`impl ServiceInterface for dyn XxxService`）。
///
/// 每个接口必须给出自己的 [`NamespacedKey`]：命名空间用插件名，名字用接口名。
/// 实现类型（`SimpleUsers`）不参与身份 —— 同一个接口的不同实现共享同一个 key，
/// 谁在位由注册顺序决定。
///
/// # Examples
///
/// ```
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
    /// 服务接口身份：命名空间 + 接口名。
    const NAME: NamespacedKey;
}
