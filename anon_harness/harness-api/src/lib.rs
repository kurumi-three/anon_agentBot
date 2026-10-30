//! harness 的契约层 + 可复用文本后端基座。
//!
//! 两个层次，放在同一个 crate 里但含义不同：
//!
//! | 模块 | 含义 | 依赖 |
//! | --- | --- | --- |
//! | `abi` / `plugin` / `host` / `service` / `proxy` / `event` / `context` / `agent` / `model` / `provider` | 跨 dylib 的**契约** | 零第三方依赖 |
//! | [`chat`] | 可复用的**实现基座** | `serde` / `serde_json` / `ureq` |
//!
//! `chat` 放这里的理由不是"契约"，而是**插件开发 API**：插件实现自己的文本后端时，
//! 可以直接用 [`chat::Chat`] 复用传输与 OpenAI 兼容协议，只写一个 [`chat::Dialect`]。
//! 宿主 `harness-core` 是 bin crate，插件根本依赖不到，所以基座不能只留在宿主里。
//!
//! 跨 dylib 的版本纪律见 [`ABI_VERSION`]：`chat` 的增删**不**改变 ABI ——
//! 它不被宿主通过 trait object 调用（宿主调的是 [`model::LlmModel`]）。

pub mod abi;
pub mod agent;
pub mod chat;
pub mod context;
pub mod event;
pub mod host;
pub mod memory;
pub mod model;
pub mod plugin;
pub mod priority;
pub mod provider;
pub mod proxy;
pub mod service;

pub use abi::{HostApi, RawService, RawStr, RawStrSlice};
pub use plugin::{
    LIFECYCLE_OK, LIFECYCLE_PANICKED, Plugin, PluginContext, PluginInfo, PluginMeta, PluginVTable,
};
pub use priority::Priority;

/// 跨 dylib 契约版本；宿主加载插件时**第一个**校验它。
///
/// # 什么时候必须 +1
///
/// 判据不是"改了代码"，而是**"旧插件配新宿主会不会不安全"**。除了函数表增删，
/// 还有一类容易漏掉的：**跨边界类型的布局变化** ——
///
/// - 边界结构体增删字段（`HostApi` / `PluginVTable` / `RawStr`）；
/// - **枚举判别式的移位**：给跨边界的枚举加 / 删 / 重排变体；
/// - **能力 trait 增删方法**：插件实现它、宿主通过 `&dyn` 调用，方法就是 vtable 槽位
///   （同理，给方法加默认实现也照样占一个槽）。
///
/// 枚举移位那条代价最高，因为**它不会报错**：`ModelRef` 从两变体变成三变体后，
/// 旧插件写入的判别值 `0`（旧的 `Decision`）在新宿主里被读成 `0`（新的 `Llm`），
/// 于是宿主拿着一个判别模型去调 `complete()` —— 静默错位，一路到未定义行为才炸。
/// 实测证据：v2→v3 改造中，未重建的示例插件让"判别模型往返"这一步打印
/// "harness:decision 不是判别模型"；重建插件后立刻恢复正常。
///
/// 版本不一致时宿主在**调用任何符号之前**就拒绝加载（`LoadError::VersionMismatch`），
/// 这正是它存在的意义：把静默错位换成一条明确的错误。
///
/// # 版本历史
///
/// - **3 → 4**：`LlmModel` 增加 `encode` / `decode`（消息转译进入生成能力契约）。
pub const ABI_VERSION: u32 = 4;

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
