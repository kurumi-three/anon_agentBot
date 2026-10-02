//! user-service 的接口包 —— 由**提供这个服务的插件**发布，别人依赖它来调用。
//!
//! 这就是 Bukkit 生态里 Vault 发布 `VaultAPI` 的那种东西。
//! 以后这个服务要加方法，就在这里追加字段（加在末尾），使用者升级依赖即可。
//!
//! 接口的每一环都能和 Java 对上：
//!
//! | Java | 这里 |
//! | --- | --- |
//! | `interface UserService` | [`UserServiceVTable`] |
//! | 方法的槽位 | vtable 的字段 |
//! | 对象引用 | [`UserService`]（实例指针 + 方法表） |
//! | `s.getOnlineUser(args)` | [`UserService::get_online_user`] |

use std::ffi::c_void;

use harness_api::RawStr;

/// user-service 的方法表：一个方法一个槽位。
///
/// **加方法只能追加在末尾** —— `#[repr(C)]` 保证前面字段的偏移不变，
/// 这样老调用方（只认前面几个字段）仍然能正常工作。
#[repr(C)]
pub struct UserServiceVTable {
    pub get_online_user: unsafe extern "C" fn(instance: *mut c_void, args: RawStr) -> RawStr,
    pub get_offline_user: unsafe extern "C" fn(instance: *mut c_void, args: RawStr) -> RawStr,
    pub release: unsafe extern "C" fn(text: RawStr),
}

/// 服务句柄 = 实例指针 + 方法表（Java 那个 fat pointer）。
///
/// 实现方构造它，调用方拿它调方法。
#[repr(C)]
#[derive(Clone, Copy)]
pub struct UserService {
    pub instance: *mut c_void,
    pub vtable: *const UserServiceVTable,
}

/// 接口名绑在类型上 —— 这样注册和查找都不用再写字符串。
impl harness_api::ServiceProvider for UserService {
    const NAME: &'static str = "user-service";
}

impl UserService {
    /// 查在线用户。
    pub fn get_online_user(&self, args_json: &str) -> String {
        let vtable = unsafe { &*self.vtable };

        self.invoke(vtable.get_online_user, args_json)
    }

    /// 查离线用户。
    pub fn get_offline_user(&self, args_json: &str) -> String {
        let vtable = unsafe { &*self.vtable };

        self.invoke(vtable.get_offline_user, args_json)
    }

    /// 调一次方法，并归还返回值的内存（谁分配谁释放）。
    fn invoke(
        &self,
        function: unsafe extern "C" fn(*mut c_void, RawStr) -> RawStr,
        args_json: &str,
    ) -> String {
        let raw = unsafe { function(self.instance, RawStr::borrowed(args_json.as_bytes())) };

        let text = unsafe { raw.to_string_lossy() };
        unsafe { ((*self.vtable).release)(raw) };

        text
    }
}

/// 给实现方用的释放函数：vtable 里直接写 `release: release_raw`。
///
/// # Safety
/// 必须传入同一个 [`harness_api::into_raw`] 的结果。
pub unsafe extern "C" fn release_raw(text: RawStr) {
    unsafe { harness_api::from_raw(text) };
}
