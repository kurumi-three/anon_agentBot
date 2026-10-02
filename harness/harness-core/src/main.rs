mod plugin;
mod service;

use std::path::PathBuf;

use harness_example_api::UserService;

fn main() {
    // 1. 加载插件（宿主把能力表交给它）
    let plugin = plugin::LoadedPlugin::load(&plugin_path());
    println!("已加载插件：{}", plugin.id());

    // 2. 启用：插件在这里注册自己实现的 user-service
    plugin.on_enable();

    // 3. 取服务 + 强转 + 调方法 —— 就是 Java 的 (UserService) obj
    let Some(users) = (unsafe { service::get::<UserService>() }) else {
        println!("user-service 未注册");
        return;
    };

    println!("\n[宿主] 调用 user-service：");
    println!("  在线用户 → {}", users.get_online_user("{}"));
    println!("  离线用户 → {}", users.get_offline_user("{}"));

    println!("\n[宿主] 已注册服务：{:?}", service::interfaces());
}

/// 插件产物：target/debug/libharness_example_plugin.so（Windows 上是 .dll）
fn plugin_path() -> PathBuf {
    let name = format!(
        "{}harness_example_plugin{}",
        std::env::consts::DLL_PREFIX,
        std::env::consts::DLL_SUFFIX
    );

    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .join("target/debug")
        .join(name)
}
