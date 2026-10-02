mod host;
mod plugin;
mod registry;

use std::ffi::c_void;
use std::path::PathBuf;

use api::{Priority, RawStr, into_raw};
use user_api::{UserService, UserServiceVTable, release_raw};

fn main() {
    // 1. 宿主先注册一个兜底实现（最低优先级，等插件来接替）
    register_default_user_service();

    // 2. 加载插件（宿主把能力表交给它）
    let plugin = plugin::LoadedPlugin::load(&plugin_path());
    println!("已加载插件：{}", plugin.id());

    // 3. 启用：插件用更高优先级注册自己的实现，接替宿主的兜底
    plugin.on_enable();

    // 4. 取服务 + 强转 + 调方法 —— 就是 Java 的 (UserService) obj
    let Some(users) = (unsafe { host::get::<UserService>(UserService::INTERFACE) }) else {
        println!("user-service 未注册");
        return;
    };

    println!("\n[宿主] 调用 user-service（现在生效的是插件的实现）：");
    println!("  在线用户 → {}", users.get_online_user("{}"));
    println!("  离线用户 → {}", users.get_offline_user("{}"));

    println!("\n[宿主] 已注册服务：{:?}", host::interfaces());
}

// ===================== 宿主提供的兜底实现 =====================

struct DefaultUserService;

unsafe extern "C" fn default_online(_instance: *mut c_void, _args: RawStr) -> RawStr {
    into_raw(r#"{"error":"宿主兜底实现：没有插件提供 user-service"}"#.to_string())
}

unsafe extern "C" fn default_offline(_instance: *mut c_void, _args: RawStr) -> RawStr {
    into_raw(r#"{"error":"宿主兜底实现：没有插件提供 user-service"}"#.to_string())
}

static DEFAULT_VTABLE: UserServiceVTable = UserServiceVTable {
    get_online_user: default_online,
    get_offline_user: default_offline,
    release: release_raw,
};

/// 把兜底实现注册进服务表。插件注册同接口时用更高优先级接替它。
fn register_default_user_service() {
    let instance: &'static DefaultUserService = Box::leak(Box::new(DefaultUserService));

    let handle: &'static UserService = Box::leak(Box::new(UserService {
        instance: (instance as *const DefaultUserService).cast_mut().cast(),
        vtable: &raw const DEFAULT_VTABLE,
    }));

    host::register(UserService::INTERFACE, handle, Priority::Lowest);
}

/// 插件产物：target/debug/libtestplugin.so（Windows 上是 testplugin.dll）
fn plugin_path() -> PathBuf {
    let name = format!(
        "{}testplugin{}",
        std::env::consts::DLL_PREFIX,
        std::env::consts::DLL_SUFFIX
    );

    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .join("target/debug")
        .join(name)
}
