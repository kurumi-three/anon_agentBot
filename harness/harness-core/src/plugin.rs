//! 插件加载器。
//!
//! 这是宿主的基础设施（不走服务表）—— 谁都得用同一套 `dlopen` 逻辑。
//! 如果哪天希望插件能接替它，再按 `user-api` 那种模式给它包一个接口包。

use std::path::Path;

use harness_api::{HostApi, PluginVTable};
use libloading::{Library, Symbol};

use crate::service::HOST_API;

/// 已加载的插件：持有跨 dylib 的函数表，并保证动态库存活。
pub struct LoadedPlugin {
    vtable: PluginVTable,
    #[allow(dead_code, reason = "保证插件存活期有效")]
    library: Library,
}

impl LoadedPlugin {
    /// 打开动态库，把宿主能力表交给它，取回它的函数表。
    pub fn load(path: &Path) -> Self {
        // 1. 打开动态库
        let library = unsafe { Library::new(path) }.unwrap();

        // 2. 按约定的名字取入口符号；类型必须和插件侧的签名一致
        let entry: Symbol<extern "C" fn(*const HostApi) -> *const PluginVTable> =
            unsafe { library.get(b"plugin_entry\0") }.unwrap();

        // 3. 调入口（宿主能力表进去，插件函数表出来）
        let vtable = unsafe { *entry(&HOST_API) };

        Self { vtable, library }
    }

    /// 插件声明的 ID。
    pub fn id(&self) -> String {
        // id 借用的是插件里的 static 字符串，不需要释放
        let raw = unsafe { (self.vtable.id)() };

        unsafe { raw.to_string_lossy() }
    }

    /// 生命周期：启用（插件通常在这里注册自己的服务）。
    pub fn on_enable(&self) {
        unsafe { (self.vtable.on_enable)() };
    }
}
