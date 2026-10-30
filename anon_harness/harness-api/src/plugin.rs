//! 插件生命周期与元数据契约。
//!
//! 插件本身只负责生命周期；**能力全部通过服务接口提供**（见各服务的 api 包）。
//!
//! 元数据在这里分两态，区别只在所有权：
//! - [`PluginMeta`]：插件作者在 `impl Plugin` 里声明的元数据，Rust 原生类型（`&'static str`）；
//! - [`PluginInfo`]：宿主经函数表 getter 读回来后自有的数据，可自由传递、排序、落日志。
//!
//! 元数据跨 dylib 由函数表上的 getter 逐个投影 —— `&'static str` 是胖指针，过不了边界。
//! 投影在**插件侧**完成且零分配（`&str` 与 [`RawStr`] 布局一致，见 [`crate::abi`]），
//! 所以不再需要一个跨边界的元数据结构。

use crate::abi::{RawStr, RawStrSlice};

/// 生命周期正常返回。
pub const LIFECYCLE_OK: i32 = 0;
/// 生命周期内部 panic，已被插件侧兜住（进程继续跑）。
///
/// 宿主当前的用法很薄：**只把它翻成一句日志**，不标记失败、也不跳过后续钩子 ——
/// `on_load` panic 之后 `on_enable` 照样会被调用。插件不要指望"宿主看到这个码会做点什么"。
pub const LIFECYCLE_PANICKED: i32 = 1;

/// 插件元数据：**由插件作者声明**（对应 Bukkit `plugin.yml` 的 name / depend / softdepend）。
///
/// 写在 `impl Plugin` 的关联常量里，用 Rust 原生类型即可，不必手工包装成边界类型 ——
/// 跨 dylib 的投影由 `export_plugin!` 生成的函数表 getter 负责。
///
/// 这是插件的**唯一身份来源**：不再单独定义 `ID` / `NAME` 常量，
/// 否则同一个名字要在两处维护，写不一致时宿主不知道以哪个为准。
#[derive(Debug, Clone, Copy)]
pub struct PluginMeta {
    /// 插件名，宿主用它做日志、依赖解析与冲突检查，必须非空。
    pub name: &'static str,
    /// 硬依赖：缺失时插件不应被启用。
    pub depends: &'static [&'static str],
    /// 软依赖：缺失时降级运行。
    pub soft_depends: &'static [&'static str],
}

/// 宿主读回来的插件信息：**拥有的数据**，可以随便传递、排序、落日志。
///
/// 与 [`PluginMeta`] 的区别只在所有权：元数据是插件里的静态借用（插件卸载即失效），
/// 本类型把字段拷成 `String` / `Vec<String>`，插件停用之后照样能拿来做诊断。
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct PluginInfo {
    pub name: String,
    pub depends: Vec<String>,
    pub soft_depends: Vec<String>,
}

impl PluginInfo {
    /// 名字为空说明插件没按契约声明身份，宿主应当拒绝加载。
    pub fn is_valid(&self) -> bool {
        !self.name.trim().is_empty()
    }
}

/// 插件运行时上下文（占位）。
///
/// 定位：宿主加载插件时构造，交给插件用来访问宿主提供的能力（服务注册与查找、日志，
/// 以及后续的配置与资源访问）。
///
/// 当前**只是架构占位**：没有成员也没有方法，也还没有接进生命周期签名 ——
/// 先定下类型与位置，是为了把「插件契约」与「LLM 上下文」分开：
/// 后者在 [`crate::context`]（消息类型、装配、窗口预算），两者不是一回事。
///
/// 私有字段表示「只能由宿主构造」：外部无法直接构造，将来替换为真实成员即可。
#[derive(Debug, Clone, Copy)]
pub struct PluginContext {
    _reserved: (),
}

pub trait Plugin {
    /// 插件身份与依赖声明。
    const PLUGIN_META: &'static PluginMeta;

    fn on_load(&self);

    /// 启用时调用：在这里注册自己实现的服务。
    fn on_enable(&self);

    fn on_disable(&self);
}

/// 跨 dylib 的函数表。插件作者不用碰，由 `export_plugin!` 生成。
///
/// 元数据走三个 getter，而不是「返回结构指针」：投影代码留在插件侧，
/// 宿主只拿 [`RawStr`] / [`RawStrSlice`] 这类纯数据 —— 于是没有一个跨边界的
/// 元数据结构需要维护，也就没有结构体加字段即 ABI 变更的约束。
#[repr(C)]
#[derive(Clone, Copy)]
pub struct PluginVTable {
    /// 插件名（借用语义，插件存活期内有效）。
    pub meta_name: unsafe extern "C" fn() -> RawStr,
    /// 硬依赖。
    pub meta_depends: unsafe extern "C" fn() -> RawStrSlice,
    /// 软依赖。
    pub meta_soft_depends: unsafe extern "C" fn() -> RawStrSlice,
    /// 生命周期：返回 [`LIFECYCLE_OK`] 或 [`LIFECYCLE_PANICKED`]。
    pub load: unsafe extern "C" fn() -> i32,
    pub enable: unsafe extern "C" fn() -> i32,
    pub disable: unsafe extern "C" fn() -> i32,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn info_requires_non_empty_name() {
        assert!(!PluginInfo::default().is_valid());
        assert!(
            !PluginInfo {
                name: "   ".to_string(),
                ..PluginInfo::default()
            }
            .is_valid()
        );
        assert!(
            PluginInfo {
                name: "hello".to_string(),
                ..PluginInfo::default()
            }
            .is_valid()
        );
    }

    #[test]
    fn meta_is_a_plain_static_declaration() {
        static META: PluginMeta = PluginMeta {
            name: "hello",
            depends: &["config"],
            soft_depends: &[],
        };

        assert_eq!(META.name, "hello");
        assert_eq!(META.depends, &["config"]);
        assert!(META.soft_depends.is_empty());
    }
}
