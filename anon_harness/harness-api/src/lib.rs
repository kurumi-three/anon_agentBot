pub mod abi;
pub mod agent;
pub mod context;
pub mod host;
pub mod memory;
pub mod plugin;
pub mod priority;
pub mod proxy;
pub mod service;

pub use abi::{HostApi, RawService, RawStr, RawStrSlice};
pub use plugin::{
    LIFECYCLE_OK, LIFECYCLE_PANICKED, Plugin, PluginContext, PluginInfo, PluginMeta, PluginVTable,
};
pub use priority::Priority;

pub const ABI_VERSION: u32 = 2;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct NamespacedKey {
    /// 命名空间：通常是插件名。
    key: &'static str,
    /// 对象名：插件自己取的名字。
    name: &'static str,
}

impl NamespacedKey {
    /// 由「命名空间 + 对象名」构造。
    pub const fn new(key: &'static str, name: &'static str) -> Self {
        Self { key, name }
    }

    /// 命名空间（通常是插件名）。
    pub const fn key(self) -> &'static str {
        self.key
    }

    /// 对象名。
    pub const fn name(self) -> &'static str {
        self.name
    }
}

impl std::fmt::Display for NamespacedKey {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(formatter, "{}:{}", self.key, self.name)
    }
}

/// 插件作者只需要这一行宏，导出全部跨 dylib 的样板。
///
/// 约定：插件类型写成 **unit struct**（`struct MyPlugin;`）—— 宏要把它放进 `static`。
///
/// 生成的导出符号：
/// - `plugin_abi_version`：契约版本，宿主**第一个**查它；
/// - `plugin_entry`：入口，宿主把能力表交进来、取回函数表。
///
/// 函数表里的元数据 getter 按 [`Plugin::PLUGIN_META`] 生成：投影在插件侧完成，
/// 且零分配（`&'static str` 与 `RawStr` 布局一致，只借指针给宿主）。
#[macro_export]
macro_rules! export_plugin {
    ($plugin:ident) => {
        const _: () = {
            use std::panic::{AssertUnwindSafe, catch_unwind};

            use $crate::abi::{HostApi, RawStr, RawStrSlice};
            use $crate::plugin::{LIFECYCLE_OK, LIFECYCLE_PANICKED, Plugin, PluginVTable};

            static PLUGIN: $plugin = $plugin;

            /// 契约版本：宿主必须在调用其他任何符号之前先校验它。
            #[unsafe(no_mangle)]
            pub extern "C" fn plugin_abi_version() -> u32 {
                $crate::ABI_VERSION
            }

            /// 插件名：`&'static str` 与 `RawStr` 布局一致，直接借用，不复制。
            unsafe extern "C" fn meta_name() -> RawStr {
                RawStr::from_static(<$plugin as Plugin>::PLUGIN_META.name)
            }

            /// 硬依赖。
            unsafe extern "C" fn meta_depends() -> RawStrSlice {
                RawStrSlice::from_str_slice(<$plugin as Plugin>::PLUGIN_META.depends)
            }

            /// 软依赖。
            unsafe extern "C" fn meta_soft_depends() -> RawStrSlice {
                RawStrSlice::from_str_slice(<$plugin as Plugin>::PLUGIN_META.soft_depends)
            }

            unsafe extern "C" fn load() -> i32 {
                guard(|| PLUGIN.on_load())
            }

            unsafe extern "C" fn enable() -> i32 {
                guard(|| PLUGIN.on_enable())
            }

            unsafe extern "C" fn disable() -> i32 {
                guard(|| PLUGIN.on_disable())
            }

            /// panic 隔离：panic 穿过 `extern "C"` 边界会直接 abort 整个宿主进程，
            /// 所以必须由**被调用方**（插件）兜住 —— 宿主侧的 `catch_unwind` 救不了。
            fn guard(action: impl FnOnce()) -> i32 {
                match catch_unwind(AssertUnwindSafe(action)) {
                    Ok(()) => LIFECYCLE_OK,
                    Err(_) => LIFECYCLE_PANICKED,
                }
            }

            static VTABLE: PluginVTable = PluginVTable {
                meta_name,
                meta_depends,
                meta_soft_depends,
                load,
                enable,
                disable,
            };

            #[unsafe(no_mangle)]
            pub extern "C" fn plugin_entry(host: *const HostApi) -> *const PluginVTable {
                $crate::host::set_host(host);
                &VTABLE
            }
        };
    };
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn key_and_name_compose_the_registry_key() {
        let key = NamespacedKey::new("hello", "greeter");

        assert_eq!(key.key(), "hello");
        assert_eq!(key.name(), "greeter");
        assert_eq!(key.to_string(), "hello:greeter");
    }

    #[test]
    fn same_object_name_in_different_namespaces_differs() {
        assert_ne!(
            NamespacedKey::new("plugin-a", "greeter").to_string(),
            NamespacedKey::new("plugin-b", "greeter").to_string(),
            "同名对象分属不同插件时不应互相顶替"
        );
    }
}
