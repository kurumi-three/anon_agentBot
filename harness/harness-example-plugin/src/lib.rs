//! 插件示例：实现 user-service 并注册它。

use std::ffi::c_void;

use harness_api::{Plugin, RawStr, export_plugin, into_raw, service};
use harness_example_api::{UserService, UserServiceVTable, release_raw};

/// 服务实例（它自己的状态放这里）
struct MyUserService;

impl MyUserService {
    fn online(&self, args: &str) -> String {
        format!(r#"{{"online":["alice","bob"],"args":{args}}}"#)
    }

    fn offline(&self, args: &str) -> String {
        format!(r#"{{"offline":["carol"],"args":{args}}}"#)
    }
}

// ===== vtable 里的方法：每个方法一个 extern "C" 包装 =====

unsafe extern "C" fn get_online_user(instance: *mut c_void, args: RawStr) -> RawStr {
    let service = unsafe { &*(instance as *const MyUserService) };
    let args = unsafe { args.to_string_lossy() };

    into_raw(service.online(&args))
}

unsafe extern "C" fn get_offline_user(instance: *mut c_void, args: RawStr) -> RawStr {
    let service = unsafe { &*(instance as *const MyUserService) };
    let args = unsafe { args.to_string_lossy() };

    into_raw(service.offline(&args))
}

static VTABLE: UserServiceVTable = UserServiceVTable {
    get_online_user,
    get_offline_user,
    release: release_raw,
};

// ===== 插件 =====

struct TestPlugin;

impl Plugin for TestPlugin {
    const ID: &'static str = "test-plugin";

    fn on_enable(&self) {
        // 服务实例放堆上，拿到 'static 引用（相当于 Java 里 new 一个对象）
        let instance: &'static MyUserService = Box::leak(Box::new(MyUserService));

        // 服务句柄 = 实例 + 方法表
        let handle: &'static UserService = Box::leak(Box::new(UserService {
            instance: (instance as *const MyUserService).cast_mut().cast(),
            vtable: &raw const VTABLE,
        }));

        // 只传句柄：接口名从 UserService::NAME 自动取
        service::register(handle);

        // 日志走宿主的能力表（由 service 模块重导出）
        service::log("test-plugin 已注册 user-service");
    }
}

export_plugin!(TestPlugin);
