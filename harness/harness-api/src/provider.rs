//! 服务提供者：把"接口名"绑在服务句柄类型上。
//!
//! 实现它之后：
//!
//! - `host::register(handle)` 自动用 `T::NAME` 当 key，**不用手写字符串**
//! - `host::get::<T>()` 同样自动取
//! - 编译器（和 IDE）会提示你必须实现 `NAME`
//!
//! 每个服务的 api 包（比如 `user-api`）负责给它自己的句柄类型实现这个 trait，
//! 所以"接口名"在项目里**只有一处定义**。

/// 能被注册/查找的服务。
pub trait ServiceProvider {
    /// 服务接口名：注册和查找都用它。
    const NAME: &'static str;
}
