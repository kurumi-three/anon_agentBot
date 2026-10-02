//! 跨 dylib 的边界类型。

use std::ffi::c_void;

/// 跨边界的字节串视图：指针 + 长度。
#[repr(C)]
#[derive(Clone, Copy)]
pub struct RawStr {
    pub ptr: *const u8,
    pub len: usize,
}

impl RawStr {
    /// 借用一段字节：**不复制**，只在本次调用期间有效。
    pub fn borrowed(bytes: &[u8]) -> Self {
        Self {
            ptr: bytes.as_ptr(),
            len: bytes.len(),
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

/// 把 `String` 的所有权交出去。
pub fn into_raw(text: String) -> RawStr {
    if text.is_empty() {
        return RawStr {
            ptr: std::ptr::null(),
            len: 0,
        };
    }

    let mut boxed = text.into_bytes().into_boxed_slice();
    let ptr = boxed.as_mut_ptr();
    let len = boxed.len();
    std::mem::forget(boxed);

    RawStr { ptr, len }
}

/// 归还 [`into_raw`] 交出的内存（谁分配谁释放）。
///
/// # Safety
/// `text` 必须来自同一次 `into_raw`，且只能归还一次。
pub unsafe fn from_raw(text: RawStr) {
    if text.ptr.is_null() || text.len == 0 {
        return;
    }

    let slice = std::ptr::slice_from_raw_parts_mut(text.ptr as *mut u8, text.len);
    drop(unsafe { Box::from_raw(slice) });
}

/// 类型擦除的服务引用（对应 Java 的 `Object` 引用）。
///
/// 服务注册表用它存"任何服务的句柄"，取出来时再强转成具体类型。
#[repr(transparent)]
#[derive(Clone, Copy)]
pub struct RawService(*const c_void);

// 裸指针默认不是 Send/Sync，这里显式声明：句柄指向的服务实例在使用期间必须一直有效。
unsafe impl Send for RawService {}
unsafe impl Sync for RawService {}

impl RawService {
    /// 空句柄：表示没有这个服务。
    pub const NULL: Self = Self(std::ptr::null());

    /// 从一个 `'static` 的服务句柄构造。
    pub fn new<T>(handle: &'static T) -> Self {
        Self((handle as *const T).cast())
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
#[repr(C)]
#[derive(Clone, Copy)]
pub struct HostApi {
    /// 写日志：`args` 是 `{"message":"..."}`。
    pub log: unsafe extern "C" fn(args: RawStr) -> RawStr,
    /// 释放上面各方法返回的内存。
    pub release: unsafe extern "C" fn(text: RawStr),
    /// 注册一个服务；返回 0 表示被接受。
    pub register_service: unsafe extern "C" fn(
        interface: RawStr,
        handle: RawService,
        priority: u32,
    ) -> i32,
    /// 取一个服务的句柄（类型擦除）。
    pub get_service: unsafe extern "C" fn(interface: RawStr) -> RawService,
}
