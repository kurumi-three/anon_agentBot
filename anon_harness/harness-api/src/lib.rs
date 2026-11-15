//! harness 的契约层 + 可复用基座。
//!
//! 契约模块（`abi` / `plugin` / `service` / `proxy` / `tool` / `event` / `context` /
//! `agent` / `model` / `provider` / `pack` / `sandbox`）零第三方依赖；可复用基座有两个：
//!
//! - [`config`]：配置文件系统（登记 / 首次生成 / 原子读写），**不依赖宿主也不依赖插件**；
//! - [`chat`]：插件开发 API（依赖 `serde` / `ureq`），放这里是因为插件依赖不到 bin crate。
//!
//! 两者的增删都不改 ABI —— 它们不是跨 dylib 契约，宿主调的是 [`model::LlmModel`] 这类接口。
//!
//! 插件与宿主的运行时通道只有一条：[`plugin::PluginContext`]（`on_load` 时传入一次），
//! 日志器 / 服务管理器都从它取 —— 不再有全局 `host` 静态
//! （cdylib 的静态量各一份，本来就共享不了）。

pub mod abi;
pub mod agent;
pub mod chat;
pub mod config;
pub mod context;
pub mod event;
pub mod memory;
pub mod model;
pub mod pack;
pub mod plugin;
pub mod priority;
pub mod provider;
pub mod proxy;
pub mod sandbox;
pub mod service;
pub mod tool;

pub use abi::{RawService, RawStr, RawStrSlice};
pub use plugin::{
    ContextSlot, LIFECYCLE_OK, LIFECYCLE_PANICKED, LogLevel, Logger, Plugin, PluginContext,
    PluginInfo, PluginMeta, PluginVTable, ServiceManager,
};
pub use priority::Priority;

/// 跨 dylib 契约版本；宿主加载插件时**第一个**校验它。
///
/// 判据不是"改了代码"，而是"旧插件配新宿主会不会不安全"。除了函数表增删，**布局变化**
/// 也必须 +1：边界结构体增删字段、跨边界枚举增删/重排变体、能力 trait 增删方法
/// （方法就是 vtable 槽位，加默认实现也照样占槽）。
///
/// 枚举移位最危险 —— 它不报错：`ModelRef` 多一个变体后，旧插件写入的判别值会被新宿主
/// 读成另一个变体，静默错位到 UB 才炸。版本不一致时宿主在调用任何符号前拒绝加载
/// （`LoadError::VersionMismatch`），把静默错位换成明确错误。
///
/// 版本历史：
/// - **3 → 4**：`LlmModel` 增加 `encode` / `decode`；
/// - **4 → 5**：删除 `HostApi` 能力表与全局 `host` 静态 —— 宿主对象直接放进 `PluginContext`；
///   生命周期改为 **只有 `on_load` 接收上下文**（`enable` / `disable` 无参，插件用
///   `ContextSlot` 自己保存与读取），函数表签名随之变化；
/// - **5 → 6**：启动代理改为服务（`harness:proxy`）——`Proxy` 增加 `name()`，删除
///   `PluginContext.proxies` 字段与 `ProxyManager`；
/// - **6 → 7**：`LlmModel` 的 `encode` / `complete` 增加 `tools` 参数（请求带工具定义），
///   `Reply` 增加 `tool_calls` 字段（工具调用回传与解析）；
/// - **7 → 8**：`LlmModel` 增加 `stream`（流式增量回调），新增跨边界枚举 `Delta`；
/// - **8 → 9**：提供商容器更名 `ProviderService` 并依附服务表 —— `register` 增加注册来源，
///   新增统一装载入口 `load`（默认方法）；内置提供商改由宿主经服务表登记，
///   装配器不再直连静态容器。
pub const ABI_VERSION: u32 = 9;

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
/// 生成两个导出符号（`plugin_abi_version` / `plugin_entry`），另外在插件 crate 里生成
/// **上下文槽位**与 `self.context()` 访问器：`on_load` 之前框架会自动保存上下文，
/// 插件不需要声明字段、也不需要写 `store`。`on_load` 本身有默认空实现。
///
/// 插件类型必须是 **unit struct**（宏要把它放进 `static`）。
///
/// ```text
/// struct MyPlugin;
///
/// impl Plugin for MyPlugin {
///     const PLUGIN_META: &'static PluginMeta = &PluginMeta { name: "my", depends: &[], soft_depends: &[] };
///     fn on_enable(&self) { self.context().log(LogLevel::Info, "启用"); }
///     fn on_disable(&self) {}
/// }
///
/// harness_api::export_plugin!(MyPlugin);
/// ```
///
/// `context()` 由宏生成，插件不要自己再定义同名方法。
#[macro_export]
macro_rules! export_plugin {
    ($plugin:ident) => {
        const _: () = {
            use std::panic::{AssertUnwindSafe, catch_unwind};

            use $crate::abi::{RawStr, RawStrSlice};
            use $crate::plugin::{
                ContextSlot, LIFECYCLE_OK, LIFECYCLE_PANICKED, Plugin, PluginVTable,
            };

            static PLUGIN: $plugin = $plugin;

            /// 上下文槽位：生命周期之前由框架自动填充。
            static CONTEXT: ContextSlot = ContextSlot::new();

            impl $plugin {
                /// 宿主上下文（等价于 Bukkit 的 `this.getLogger()` / `this.getServicesManager()`）。
                ///
                /// 由 `export_plugin!` 生成；`on_load` 之前调用会 panic。
                pub fn context(&self) -> &'static PluginContext {
                    CONTEXT.get()
                }
            }

            /// 契约版本：宿主必须在调用其他任何符号之前先校验它。
            #[unsafe(no_mangle)]
            pub extern "C" fn plugin_abi_version() -> u32 {
                $crate::ABI_VERSION
            }

            /// 插件名：布局一致，直接借用，不复制。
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

            /// 唯一接收上下文的生命周期：**先保存，再调用插件**。
            unsafe extern "C" fn load(context: *const PluginContext) -> i32 {
                guard(|| {
                    CONTEXT.store(unsafe { &*context });
                    PLUGIN.on_load();
                })
            }

            unsafe extern "C" fn enable() -> i32 {
                guard(|| PLUGIN.on_enable())
            }

            unsafe extern "C" fn disable() -> i32 {
                guard(|| PLUGIN.on_disable())
            }

            /// panic 穿过 `extern "C"` 会 abort 整个宿主，必须由被调用方兜住。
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
            pub extern "C" fn plugin_entry() -> *const PluginVTable {
                &VTABLE
            }
        };
    };
}
