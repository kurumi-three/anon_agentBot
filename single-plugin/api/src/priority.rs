//! 服务优先级：同名接口时，高优先级接替低优先级。
//!
//! 宿主可以用低优先级注册一个默认实现，插件用高优先级注册自己的实现来接替它。

#[repr(u32)]
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Default)]
pub enum Priority {
    Lowest = 0,
    Low = 1,
    #[default]
    Normal = 2,
    High = 3,
    Highest = 4,
}
