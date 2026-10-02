pub mod abi;
pub mod host;
pub mod plugin;
pub mod priority;
pub mod provider;
pub mod service;

pub use abi::{HostApi, RawService, RawStr, from_raw, into_raw};
pub use plugin::{Plugin, PluginVTable};
pub use priority::Priority;
pub use provider::ServiceProvider;

/// 插件作者只需要这一行宏，导出全部跨 dylib 的样板。
#[macro_export]
macro_rules! export_plugin {
    ($name:ident) => {
        const _: () = {
            use $crate::abi::RawStr;
            use $crate::plugin::{Plugin, PluginVTable};

            static PLUGIN: $name = $name;

            unsafe extern "C" fn id() -> RawStr {
                RawStr::borrowed(<$name as Plugin>::ID.as_bytes())
            }

            // panic 隔离：extern "C" 里 panic 会 abort 整个宿主进程
            unsafe extern "C" fn on_enable() {
                let _ = std::panic::catch_unwind(|| PLUGIN.on_enable());
            }

            static VTABLE: PluginVTable = PluginVTable { id, on_enable };

            #[unsafe(no_mangle)]
            pub extern "C" fn plugin_entry(
                host: *const $crate::abi::HostApi,
            ) -> *const PluginVTable {
                $crate::host::set_host(host);
                &VTABLE
            }
        };
    };
}
