//! 插件生命周期契约。
//!
//! 插件本身只负责生命周期；**能力全部通过服务接口提供**（见各服务的 api 包）。

use crate::abi::RawStr;

pub trait Plugin {
    /// 插件唯一标识（对应 Bukkit `plugin.yml` 的 name）。
    const ID: &'static str;

    /// 启用时调用：在这里注册自己实现的服务。
    fn on_enable(&self);
}

/// 跨 dylib 的函数表。插件作者不用碰，由 `export_plugin!` 生成。
#[repr(C)]
#[derive(Clone, Copy)]
pub struct PluginVTable {
    /// 插件 ID。
    pub id: unsafe extern "C" fn() -> RawStr,
    /// 生命周期：启用。
    pub on_enable: unsafe extern "C" fn(),
}
