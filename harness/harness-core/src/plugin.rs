//! 插件加载器。
//!
//! 这是宿主的基础设施（不走服务表）—— 谁都得用同一套 `dlopen` 逻辑。
//! 如果哪天希望插件能接替它，再按服务接口包那种模式给它包一个接口包。

use std::error::Error;
use std::fmt;
use std::path::{Path, PathBuf};

use harness_api::{ABI_VERSION, HostApi, PluginDescriptor, PluginMeta, PluginVTable};
use libloading::{Library, Symbol};

use crate::service::HOST_API;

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
    meta: PluginMeta,
    vtable: PluginVTable,
    #[allow(dead_code, reason = "保证插件存活期有效：库一旦卸载，函数表就是野指针")]
    library: Library,
}

impl LoadedPlugin {
    /// 打开动态库，把宿主能力表交给它，取回它的函数表与元数据。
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

        // 3. 取入口符号：宿主能力表进去，插件函数表出来
        let entry: Symbol<extern "C" fn(*const HostApi) -> *const PluginVTable> =
            unsafe { library.get(b"plugin_entry\0") }.map_err(|error| LoadError::MissingEntry {
                reason: error.to_string(),
            })?;
        let vtable = unsafe { *entry(&HOST_API) };

        // 4. 读元数据：描述符是插件里的静态投影，这里拷一份成宿主自己的数据
        let meta = LoadedPlugin::read_meta(&vtable)?;

        Ok(Self {
            path: path.to_path_buf(),
            meta,
            vtable,
            library,
        })
    }

    /// 插件路径。
    pub fn path(&self) -> &Path {
        &self.path
    }

    /// 插件元数据（name / depends / soft_depends）。
    pub fn meta(&self) -> &PluginMeta {
        &self.meta
    }

    /// 生命周期：加载。
    pub fn on_load(&self) -> i32 {
        unsafe { (self.vtable.load)() }
    }

    /// 生命周期：启用 —— 插件通常在这里注册自己实现的服务。
    pub fn enable(&self) -> i32 {
        unsafe { (self.vtable.enable)() }
    }

    /// 生命周期：停用。
    pub fn disable(&self) -> i32 {
        unsafe { (self.vtable.disable)() }
    }

    fn read_meta(vtable: &PluginVTable) -> Result<PluginMeta, LoadError> {
        let descriptor: *const PluginDescriptor = unsafe { (vtable.describe)() };
        if descriptor.is_null() {
            return Err(LoadError::InvalidMeta);
        }

        let meta = unsafe { (*descriptor).read() };
        if !meta.is_valid() {
            return Err(LoadError::InvalidMeta);
        }

        Ok(meta)
    }
}
