//! 插件生命周期、元数据与运行时上下文。插件只负责生命周期，能力全部通过服务接口提供。
//!
//! 元数据分两态： [`PluginMeta`] 是插件侧声明（`&'static str`），[`PluginInfo`] 是宿主
//! 读回来的自有数据。跨 dylib 由函数表 getter 零分配投影（`&'static str` 是胖指针，过不了边界）。
//!
//! # 运行时上下文
//!
//! 宿主在 **`on_load`** 时把 [`PluginContext`] 传进来一次 —— 里面是**直接可用的对象**：
//! 日志器、服务管理器、启动代理管理器。**保存是框架的事**：`export_plugin!` 在插件 crate 里
//! 生成一个 [`ContextSlot`] 和 `self.context()` 访问器，`on_load` 之前就把上下文存好了。
//!
//! 插件因此不需要声明字段、不需要写 `store`，直接 `self.context().log(...)` 即可 ——
//! 等价于 Bukkit 的 `this.getLogger()`。`on_load` 本身**有默认空实现**，只在需要做加载期
//! 准备时才实现它（即使实现了也不用管保存，框架已经存过了）。
//!
//! 它替代了旧版的全局 `host` 静态与 `HostApi` 能力表：插件是 cdylib，`static` 在宿主与插件里
//! 各一份，全局变量本来就不可能共享；**由入口持有、按需传递**才是可靠做法
//! （与 JVM 共享类加载器的 Bukkit 不同）。

use std::sync::Arc;
use std::sync::OnceLock;

use crate::NamespacedKey;
use crate::abi::{RawService, RawStr, RawStrSlice};
use crate::priority::Priority;

/// 生命周期正常返回。
pub const LIFECYCLE_OK: i32 = 0;
/// 生命周期内部 panic，已被插件侧兜住。宿主只把它翻成一句日志，不跳过后续钩子。
pub const LIFECYCLE_PANICKED: i32 = 1;

/// 日志级别：与宿主日志系统的级别一一对应。
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum LogLevel {
    /// 错误。
    Error,
    /// 警告。
    Warn,
    /// 常规运行信息。
    Info,
    /// 诊断细节（默认不输出）。
    Debug,
    /// 最细粒度。
    Trace,
}

/// 插件日志器：宿主实现，经 [`PluginContext`] 交给插件。
pub trait Logger: Send + Sync {
    /// 写一条日志；格式、过滤与去处都由宿主决定。
    fn log(&self, level: LogLevel, message: &str);
}

/// 服务管理器（对应 Bukkit 的 `ServicesManager`）：按身份登记与查找。
///
/// 方法刻意**非泛型** —— trait object 不能带泛型方法。按接口类型注册/查找留在
/// [`crate::service`] 的自由函数里：它们先算 `I::NAME`、把实现擦成句柄，再调这里。
pub trait ServiceManager: Send + Sync {
    /// 登记一个服务句柄；同名时按优先级接替。
    fn register(&self, key: NamespacedKey, service: RawService, priority: Priority) -> bool;

    /// 按身份取句柄；未命中返回 [`RawService::NULL`]。
    fn get(&self, key: NamespacedKey) -> RawService;
}

/// 启动代理管理器：启动方式按**名字**唯一，同名覆盖。
pub trait ProxyManager: Send + Sync {
    /// 登记一个启动代理句柄；身份会归一化成名字后落表。
    fn register(&self, key: NamespacedKey, proxy: RawService) -> bool;
}

/// 插件运行时上下文：宿主入口构造，`on_load` 时传入一次，由 `export_plugin!` 自动保存。
///
/// 字段私有：插件通过 `self.context()`（宏生成）或 [`ContextSlot`] 取。
/// 要留到生命周期之后用（事件监听器、后台线程），`clone()` 一份即可 ——
/// 内部是 `Arc`，clone 只是引用计数。
///
/// # 跨边界约定
///
/// 字段是三个 `Arc` 包装的 trait object（胖指针）。它只以 `*const PluginContext` 的形式
/// 过边界，两侧编译同一份定义、同一工具链 —— 与项目其他跨边界类型同一条前提。
#[repr(C)]
#[derive(Clone)]
pub struct PluginContext {
    /// 日志器实例。
    logger: Arc<dyn Logger>,
    /// 服务管理器。
    services: Arc<dyn ServiceManager>,
    /// 启动代理管理器。
    proxies: Arc<dyn ProxyManager>,
}

impl std::fmt::Debug for PluginContext {
    /// 只给类型名：里面是三个 trait object，打印地址对排查没有帮助。
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter.write_str("PluginContext")
    }
}

impl PluginContext {
    /// 由宿主入口构造（插件作者不要调用）。
    #[doc(hidden)]
    pub fn new(
        logger: Arc<dyn Logger>,
        services: Arc<dyn ServiceManager>,
        proxies: Arc<dyn ProxyManager>,
    ) -> Self {
        Self {
            logger,
            services,
            proxies,
        }
    }

    /// 日志器实例。
    pub fn logger(&self) -> &dyn Logger {
        &*self.logger
    }

    /// 服务管理器。
    pub fn services(&self) -> &dyn ServiceManager {
        &*self.services
    }

    /// 启动代理管理器。
    pub fn proxies(&self) -> &dyn ProxyManager {
        &*self.proxies
    }

    /// 写一条日志。
    pub fn log(&self, level: LogLevel, message: &str) {
        self.logger.log(level, message);
    }
}

/// 上下文的存储槽：由 `export_plugin!` 在插件 crate 里生成，并在 `on_load` 之前自动填充。
///
/// 插件作者通常不直接碰它 —— 宏生成的 `self.context()` 就是这个槽位的读取入口。
/// 需要自定义访问器时用 [`ContextSlot::get`] / [`ContextSlot::try_get`]。
#[derive(Debug, Default)]
pub struct ContextSlot(OnceLock<PluginContext>);

impl ContextSlot {
    /// 空槽位。
    pub const fn new() -> Self {
        Self(OnceLock::new())
    }

    /// 保存上下文；重复调用只保留第一次（`on_load` 只应执行一次）。
    pub fn store(&self, context: &PluginContext) {
        let _ = self.0.set(context.clone());
    }

    /// 取上下文。
    ///
    /// # Panics
    ///
    /// 还没保存过就取（`on_load` 之前、或 `on_load` 提前 panic）。想让这种情况可处理，
    /// 用 [`ContextSlot::try_get`]。
    pub fn get(&self) -> &PluginContext {
        self.0
            .get()
            .expect("PluginContext 尚未保存：on_load 必须先于其他生命周期")
    }

    /// 取上下文；还没保存时返回 `None`。
    pub fn try_get(&self) -> Option<&PluginContext> {
        self.0.get()
    }
}

/// 插件元数据：由插件作者在 `impl Plugin` 里声明，是插件的**唯一身份来源**。
#[derive(Debug, Clone, Copy)]
pub struct PluginMeta {
    /// 插件名，必须非空。
    pub name: &'static str,
    /// 硬依赖：缺失时插件不应被启用。
    pub depends: &'static [&'static str],
    /// 软依赖：缺失时降级运行。
    pub soft_depends: &'static [&'static str],
}

/// 宿主读回来的插件信息（自有数据，可传递、排序、落日志）。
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

pub trait Plugin {
    /// 插件身份与依赖声明。
    const PLUGIN_META: &'static PluginMeta;

    /// 动态库加载完成、其他生命周期还没开始：**唯一**接收上下文的入口。
    ///
    /// **默认实现为空**（对应 Bukkit 的 `onLoad`）：上下文由 `export_plugin!` 在调用本方法
    /// 之前自动保存，插件要用的就是 `self.context()`。
    fn on_load(&self) {}

    /// 启用时调用：在这里注册自己实现的服务。
    fn on_enable(&self);

    /// 停用时调用：宿主保证在进程退出前按逆序调用一次。
    fn on_disable(&self);
}

/// 跨 dylib 的函数表，由 `export_plugin!` 生成。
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
    ///
    /// 只有 `load` 带上下文：其余两个不接收参数，插件从自己保存的槽位取。
    pub load: unsafe extern "C" fn(*const PluginContext) -> i32,
    pub enable: unsafe extern "C" fn() -> i32,
    pub disable: unsafe extern "C" fn() -> i32,
}
