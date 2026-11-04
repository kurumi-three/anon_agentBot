//! 插件加载器。
//!
//! 这是宿主的基础设施（不走服务表）—— 谁都得用同一套 `dlopen` 逻辑。
//! 如果哪天希望插件能接替它，再按服务接口包那种模式给它包一个接口包。
//!
//! 宿主不往 `plugin_entry` 里塞任何东西：上下文只在 `on_load` 时传入一次，
//! 由插件自己保存（`ContextSlot`），之后的生命周期不再携带参数。

use std::error::Error;
use std::fmt;
use std::path::{Path, PathBuf};

use harness_api::{ABI_VERSION, PluginContext, PluginInfo, PluginVTable};
use libloading::{Library, Symbol};

/// 加载失败的原因。逐插件容错：坏插件只让自己变成 `Failed`，不中断别的插件。
#[derive(Debug)]
pub enum LoadError {
    /// 打不开动态库：文件缺失、不是动态库、架构不对。
    Open { reason: String },
    /// 没有版本符号：不是按 harness 契约编出来的库。
    MissingVersion { reason: String },
    /// 契约版本不匹配。破坏兼容的改动会走到这里。
    VersionMismatch { expected: u32, actual: u32 },
    /// 没有入口符号。
    MissingEntry { reason: String },
    /// 元数据非法（例如没声明 name）—— 宿主无法用它做依赖解析与日志。
    InvalidMeta,
}

impl fmt::Display for LoadError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Open { reason } => write!(formatter, "打开动态库失败：{reason}"),
            Self::MissingVersion { reason } => {
                write!(formatter, "缺 plugin_abi_version 符号：{reason}")
            }
            Self::VersionMismatch { expected, actual } => write!(
                formatter,
                "契约版本不匹配：插件为 {actual}，宿主期望 {expected}"
            ),
            Self::MissingEntry { reason } => write!(formatter, "缺 plugin_entry 符号：{reason}"),
            Self::InvalidMeta => write!(formatter, "插件元数据非法：name 为空"),
        }
    }
}

impl Error for LoadError {}

/// 已加载的插件：持有跨 dylib 的函数表与元数据，并保证动态库存活。
pub struct LoadedPlugin {
    path: PathBuf,
    /// 元数据已读成宿主自己的数据，不再依赖插件的内存。
    info: PluginInfo,
    vtable: PluginVTable,
    #[allow(dead_code, reason = "保证插件存活期有效：库一旦卸载，函数表就是野指针")]
    library: Library,
}

impl LoadedPlugin {
    /// 打开动态库，取回它的函数表与元数据（上下文在 `on_load` 时才交出去）。
    pub fn load(path: &Path) -> Result<Self, LoadError> {
        // 1. 打开动态库
        let library = unsafe { Library::new(path) }.map_err(|error| LoadError::Open {
            reason: error.to_string(),
        })?;

        // 2. 先校验契约版本 —— 必须早于任何其他符号调用
        let version: Symbol<extern "C" fn() -> u32> = unsafe {
            library.get(b"plugin_abi_version\0")
        }
        .map_err(|error| LoadError::MissingVersion {
            reason: error.to_string(),
        })?;

        let actual = version();
        if actual != ABI_VERSION {
            return Err(LoadError::VersionMismatch {
                expected: ABI_VERSION,
                actual,
            });
        }

        // 3. 取入口符号：插件返回自己的函数表（上下文只在 on_load 时传）
        let entry: Symbol<extern "C" fn() -> *const PluginVTable> =
            unsafe { library.get(b"plugin_entry\0") }.map_err(|error| LoadError::MissingEntry {
                reason: error.to_string(),
            })?;
        let vtable = unsafe { *entry() };

        // 4. 读元数据：函数表 getter 逐个投影，宿主这边拷成自有数据
        let info = LoadedPlugin::read_info(&vtable)?;

        Ok(Self {
            path: path.to_path_buf(),
            info,
            vtable,
            library,
        })
    }

    /// 插件路径。
    pub fn path(&self) -> &Path {
        &self.path
    }

    /// 插件信息（name / depends / soft_depends）：宿主拥有的数据。
    pub fn info(&self) -> &PluginInfo {
        &self.info
    }

    /// 生命周期：加载（唯一接收上下文的调用，插件在这里保存它）。
    pub fn on_load(&self, context: &PluginContext) -> i32 {
        unsafe { (self.vtable.load)(context) }
    }

    /// 生命周期：启用 —— 插件通常在这里注册自己实现的服务。
    pub fn enable(&self) -> i32 {
        unsafe { (self.vtable.enable)() }
    }

    /// 生命周期：停用。
    pub fn disable(&self) -> i32 {
        unsafe { (self.vtable.disable)() }
    }

    /// 读元数据：三次 getter 调用，投影在插件侧完成，宿主这边拷成自有数据。
    ///
    /// # Safety
    /// 调用方保证动态库仍然存活（`LoadedPlugin` 持有 `Library`）。
    fn read_info(vtable: &PluginVTable) -> Result<PluginInfo, LoadError> {
        let info = unsafe {
            PluginInfo {
                name: (vtable.meta_name)().to_string_lossy(),
                depends: (vtable.meta_depends)().to_strings(),
                soft_depends: (vtable.meta_soft_depends)().to_strings(),
            }
        };

        if !info.is_valid() {
            return Err(LoadError::InvalidMeta);
        }

        Ok(info)
    }
}
