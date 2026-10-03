//! 插件生命周期与元数据契约。
//!
//! 插件本身只负责生命周期；**能力全部通过服务接口提供**（见各服务的 api 包）。

use crate::abi::{RawStr, RawStrSlice};

/// 跨 dylib 契约版本：破坏兼容的改动必须 +1。
///
/// 宿主要求**先校验版本、再调用其他任何符号**，所以它由独立的 `plugin_abi_version`
/// 导出（见 `export_plugin!`），而不是塞进函数表里 —— 版本不明时连拿函数表都不安全。
pub const ABI_VERSION: u32 = 1;

/// 生命周期正常返回。
pub const LIFECYCLE_OK: i32 = 0;
/// 生命周期内部 panic，已被插件侧兜住（宿主据此把插件标记为失败，进程继续跑）。
pub const LIFECYCLE_PANICKED: i32 = 1;

/// 插件元数据（对应 Bukkit `plugin.yml` 的 name / depend / softdepend）。
///
/// 这是插件的**唯一身份来源**：不再单独定义 `ID` / `NAME` 常量，
/// 否则同一个名字要在两处维护，写不一致时宿主不知道以哪个为准。
#[derive(Debug, Clone, Copy)]
pub struct PluginContext {
    /// 插件名，宿主用它做日志、依赖解析与冲突检查，必须非空。
    pub name: &'static str,
    /// 硬依赖：缺失时插件不应被启用。
    pub depends: &'static [&'static str],
    /// 软依赖：缺失时降级运行。
    pub soft_depends: &'static [&'static str],
}

/// 元数据在边界上的投影。
///
/// `PluginContext` 里的 `&'static str` 是胖指针，宿主读不懂；这里换成纯 C 布局，
/// 由插件投影一次（见 `export_plugin!` 生成的 `describe`），宿主直接读。
#[repr(C)]
#[derive(Clone, Copy)]
pub struct PluginDescriptor {
    pub name: RawStr,
    pub depends: RawStrSlice,
    pub soft_depends: RawStrSlice,
}

impl PluginDescriptor {
    /// 由插件在 `describe` 里调用一次。
    pub fn from_context(context: &'static PluginContext) -> Self {
        Self {
            name: RawStr::borrowed(context.name.as_bytes()),
            depends: RawStrSlice::from_strs(context.depends),
            soft_depends: RawStrSlice::from_strs(context.soft_depends),
        }
    }

    /// 宿主侧调用：读成宿主自己的数据（读完就可以不管插件的内存了）。
    ///
    /// # Safety
    /// 描述符必须来自本进程内仍然存活的插件。
    pub unsafe fn read(self) -> PluginMeta {
        PluginMeta {
            name: unsafe { self.name.to_string_lossy() },
            depends: unsafe { self.depends.to_strings() },
            soft_depends: unsafe { self.soft_depends.to_strings() },
        }
    }
}

/// 宿主侧读出来的插件元数据：拥有的数据，可以随便传递、排序、落日志。
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct PluginMeta {
    pub name: String,
    pub depends: Vec<String>,
    pub soft_depends: Vec<String>,
}

impl PluginMeta {
    /// 名字为空说明插件没按契约声明身份，宿主应当拒绝加载。
    pub fn is_valid(&self) -> bool {
        !self.name.trim().is_empty()
    }
}

pub trait Plugin {
    /// 插件身份与依赖声明。
    const PLUGIN_CONTEXT: &'static PluginContext;

    fn on_load(&self);

    /// 启用时调用：在这里注册自己实现的服务。
    fn on_enable(&self);

    fn on_disable(&self);
}

/// 跨 dylib 的函数表。插件作者不用碰，由 `export_plugin!` 生成。
#[repr(C)]
#[derive(Clone, Copy)]
pub struct PluginVTable {
    /// 元数据：返回插件内静态投影的指针（借用，不需要释放）。
    pub describe: unsafe extern "C" fn() -> *const PluginDescriptor,
    /// 生命周期：返回 [`LIFECYCLE_OK`] 或 [`LIFECYCLE_PANICKED`]。
    pub load: unsafe extern "C" fn() -> i32,
    pub enable: unsafe extern "C" fn() -> i32,
    pub disable: unsafe extern "C" fn() -> i32,
}
