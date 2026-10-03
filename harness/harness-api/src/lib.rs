pub mod abi;
pub mod plugin;
pub mod priority;
pub mod service;
pub mod context;

pub use abi::{HostApi, RawService, RawStr, RawStrSlice};
pub use plugin::{
    ABI_VERSION, LIFECYCLE_OK, LIFECYCLE_PANICKED, Plugin, PluginContext, PluginDescriptor,
    PluginMeta, PluginVTable,
};
pub use priority::Priority;

/// 插件作者只需要这一行宏，导出全部跨 dylib 的样板。
///
/// 约定：插件类型写成 **unit struct**（`struct MyPlugin;`）—— 宏要把它放进 `static`。
///
/// 生成的导出符号：
/// - `plugin_abi_version`：契约版本，宿主**第一个**查它；
/// - `plugin_entry`：入口，宿主把能力表交进来、取回函数表。
#[macro_export]
macro_rules! export_plugin {
    ($plugin:ident) => {
        const _: () = {
            use std::panic::{AssertUnwindSafe, catch_unwind};
            use std::sync::OnceLock;

            use $crate::abi::HostApi;
            use $crate::plugin::{
                ABI_VERSION, LIFECYCLE_OK, LIFECYCLE_PANICKED, Plugin, PluginDescriptor,
                PluginVTable,
            };

            static PLUGIN: $plugin = $plugin;
            static DESCRIPTOR: OnceLock<PluginDescriptor> = OnceLock::new();

            /// 契约版本：宿主必须在调用其他任何符号之前先校验它。
            #[unsafe(no_mangle)]
            pub extern "C" fn plugin_abi_version() -> u32 {
                ABI_VERSION
            }

            /// 元数据：投影一次后常驻，宿主按借用语义读取。
            unsafe extern "C" fn describe() -> *const PluginDescriptor {
                DESCRIPTOR.get_or_init(|| {
                    PluginDescriptor::from_context(<$plugin as Plugin>::PLUGIN_CONTEXT)
                })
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
                describe,
                load,
                enable,
                disable,
            };

            #[unsafe(no_mangle)]
            pub extern "C" fn plugin_entry(host: *const HostApi) -> *const PluginVTable {
                $crate::service::set_host(host);
                &VTABLE
            }
        };
    };
}
