//! 跨 dylib 的边界类型。
//!
//! 这里只放 `#[repr(C)]` 的纯数据：宿主与插件各静态链接一份 `harness-api`，
//! 凡是有 Rust 布局语义的类型（`String` / `Vec<T>` / trait object / `&str` 胖指针）
//! 跨边界传递都是 UB，必须先在边界上投影成下面这几种形状。

use std::ffi::c_void;

/// 跨边界的字节串视图：指针 + 长度。
///
/// 借用语义：**不复制、不拥有**，只在提供方存活期间有效；
/// 也不保证 NUL 结尾，接收方必须按 `len` 截取。
#[repr(C)]
#[derive(Clone, Copy)]
pub struct RawStr {
    pub ptr: *const u8,
    pub len: usize,
}

// 视图不拥有数据，只在提供方存活期内有效；标成 Send/Sync 是为了能放进 `static`，
// 跨线程使用时由调用方保证提供方仍然存活（与 `RawService` 同一约定）。
unsafe impl Send for RawStr {}
unsafe impl Sync for RawStr {}

impl RawStr {
    /// 空视图：表示"没有这个值"。
    pub const EMPTY: Self = Self {
        ptr: std::ptr::null(),
        len: 0,
    };
    /// 借用一段字节，不复制。
    pub fn borrowed(bytes: &[u8]) -> Self {
        Self {
            ptr: bytes.as_ptr(),
            len: bytes.len(),
        }
    }

    /// 借用一段静态字符串，不复制。`const` 可用 —— 插件侧投影静态元数据走它。
    pub const fn from_static(value: &'static str) -> Self {
        Self {
            ptr: value.as_ptr(),
            len: value.len(),
        }
    }

    /// 转成 Rust 字符串；空指针或非法 UTF-8 都不会 panic。
    ///
    /// # Safety
    /// `ptr` / `len` 必须指向有效可读的内存。
    pub unsafe fn to_string_lossy(self) -> String {
        if self.ptr.is_null() || self.len == 0 {
            return String::new();
        }

        let bytes = unsafe { std::slice::from_raw_parts(self.ptr, self.len) };
        String::from_utf8_lossy(bytes).into_owned()
    }
}

/// 跨边界的字符串数组视图：指向 `RawStr` 数组的指针 + 长度。
///
/// 对应 Rust 的 `&'static [&'static str]` —— 后者是两层胖指针，不能直接过边界。
#[repr(C)]
#[derive(Clone, Copy)]
pub struct RawStrSlice {
    pub ptr: *const RawStr,
    pub len: usize,
}

// 同 `RawStr`：数组本身由提供方（插件）持有，宿主只借用。
unsafe impl Send for RawStrSlice {}
unsafe impl Sync for RawStrSlice {}

impl RawStrSlice {
    /// 空视图。
    pub const EMPTY: Self = Self {
        ptr: std::ptr::null(),
        len: 0,
    };

    /// 把静态字符串切片投影成扁平数组视图：**不复制、不分配、不泄漏**。
    ///
    /// `&'static str` 与 [`RawStr`] 都是 `(ptr, len)`，元素布局一致（见文件末尾的编译期断言），
    /// 所以整个切片可以原样借给宿主读。数组与插件的静态数据同寿命，
    /// 由提供方（插件）持有并借给宿主，因此不需要任何释放约定。
    pub fn from_str_slice(values: &'static [&'static str]) -> Self {
        if values.is_empty() {
            return Self::EMPTY;
        }

        Self {
            ptr: values.as_ptr().cast(),
            len: values.len(),
        }
    }

    /// 读出全部字符串。
    ///
    /// # Safety
    /// 必须来自同进程内 [`RawStrSlice::from_str_slice`] 的投影，且提供方仍然存活。
    pub unsafe fn to_strings(self) -> Vec<String> {
        if self.ptr.is_null() || self.len == 0 {
            return Vec::new();
        }

        let raws = unsafe { std::slice::from_raw_parts(self.ptr, self.len) };
        raws.iter()
            .map(|raw| unsafe { raw.to_string_lossy() })
            .collect()
    }
}

/// 类型擦除的服务引用（对应 Java 的 `Object` 引用）。
///
/// 服务注册表用它存"任何服务的引用"，取出来时按接口类型还原 ——
/// 接口既可以是具体类型，也可以是 trait object（`&'static dyn UserService`）。
///
/// # Examples
///
/// 存取往返（纯内存操作，不涉及宿主，可以直接运行）：
///
/// ```
/// use harness_api::RawService;
///
/// trait UserService {
///     fn display_name(&self, id: &str) -> String;
/// }
///
/// struct SimpleUsers;
///
/// impl UserService for SimpleUsers {
///     fn display_name(&self, id: &str) -> String {
///         format!("用户 {id}")
///     }
/// }
///
/// static USERS: SimpleUsers = SimpleUsers;
///
/// let handle = RawService::store::<dyn UserService>(&USERS);
/// let users = unsafe { handle.load::<dyn UserService>() }.unwrap();
///
/// assert_eq!(users.display_name("42"), "用户 42");
/// ```
#[repr(transparent)]
#[derive(Clone, Copy)]
pub struct RawService(*const c_void);

// 裸指针默认不是 Send/Sync，这里显式声明。
//
// **前提（属于契约，编译期替它背不了书）**：被指对象必须是 `Sync`，
// 或者该句柄只在单线程使用。`store` 是安全函数且不要求 `T: Sync`，
// 所以这条前提由调用方负责 —— 写在这里，免得被读成"随便什么都能跨线程"。
unsafe impl Send for RawService {}
unsafe impl Sync for RawService {}

impl RawService {
    /// 空句柄：表示没有这个服务。
    pub const NULL: Self = Self(std::ptr::null());

    /// 存下一个 `'static` 的服务引用。
    ///
    /// 实现上把引用本身放进一个 `'static` 槽位（注册时一次性泄漏 8 字节），取用时原样取回：
    /// 这样 trait object 的胖指针不需要手工拆装，也不必等 `ptr::from_raw_parts` 稳定。
    pub fn store<T: ?Sized>(service: &'static T) -> Self {
        let slot: &'static &'static T = Box::leak(Box::new(service));
        Self(slot as *const &'static T as *const c_void)
    }

    /// 取回引用；空句柄返回 `None`。
    ///
    /// # Safety
    /// 必须用**存进去时的同一类型** `T`：用别的类型取就是类型混淆。
    pub unsafe fn load<T: ?Sized>(self) -> Option<&'static T> {
        if self.0.is_null() {
            return None;
        }

        let slot = unsafe { &*(self.0 as *const &'static T) };
        Some(*slot)
    }

    /// 取出裸指针。
    pub fn ptr(self) -> *const c_void {
        self.0
    }

    /// 是否是空句柄。
    pub fn is_null(self) -> bool {
        self.0.is_null()
    }
}

/// 宿主交给插件的能力表。
///
/// 为什么必须走这张表：`static` 在宿主和插件里各有一份（rlib 被静态链接了两次），
/// 插件直接摸宿主的注册表或日志系统，摸到的只会是自己那份空副本。
#[repr(C)]
#[derive(Clone, Copy)]
pub struct HostApi {
    /// 写日志：借用语义，宿主立即消费。
    pub log: unsafe extern "C" fn(message: RawStr),
    /// 注册一个服务；返回 0 表示被接受。
    pub register_service:
        unsafe extern "C" fn(interface: RawStr, handle: RawService, priority: u32) -> i32,
    /// 取一个服务的句柄（类型擦除）。
    pub get_service: unsafe extern "C" fn(interface: RawStr) -> RawService,
    /// 注册一个启动代理；返回 0 表示被接受。
    ///
    /// 启动方式按**名字**唯一（`harness:tui` 与 `hello:tui` 是同一个 `tui`），
    /// 所以这里没有优先级参数：同名时后注册者覆盖，由宿主记一条冲突警告。
    /// 也没有对应的 `get_proxy` —— 挑哪种启动方式是宿主的事，插件不需要取。
    pub register_proxy: unsafe extern "C" fn(key: RawStr, handle: RawService) -> i32,
}

// [`RawStrSlice::from_str_slice`] 的前提是 `&str` 与 [`RawStr`] 布局等价。
// 编译期兜住大小与对齐；字段顺序（ptr 在前、len 在后）由 `abi` 的契约测试保证。
const _: () = assert!(size_of::<&str>() == size_of::<RawStr>());
const _: () = assert!(align_of::<&str>() == align_of::<RawStr>());

#[cfg(test)]
mod tests {
    use super::*;

    static DEPENDS: &[&str] = &["harness-api", "config", "很长的中文依赖名"];

    #[test]
    fn projects_static_slice_without_copying() {
        let projected = RawStrSlice::from_str_slice(DEPENDS);

        assert_eq!(
            unsafe { projected.to_strings() },
            vec!["harness-api", "config", "很长的中文依赖名"]
        );
    }

    #[test]
    fn projects_empty_slice_as_empty_view() {
        let projected = RawStrSlice::from_str_slice(&[]);

        assert!(projected.ptr.is_null());
        assert_eq!(projected.len, 0);
        assert!(unsafe { projected.to_strings() }.is_empty());
    }

    #[test]
    fn projects_static_str() {
        static NAME: &str = "hello";

        assert_eq!(
            unsafe { RawStr::from_static(NAME).to_string_lossy() },
            "hello"
        );
    }

    #[test]
    fn empty_view_reads_as_empty_string() {
        assert_eq!(unsafe { RawStr::EMPTY.to_string_lossy() }, "");
    }
}
