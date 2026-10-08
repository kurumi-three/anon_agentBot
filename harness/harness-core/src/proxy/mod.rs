//! 宿主侧的启动代理门面：注册 / 取回 / 列名字。
//!
//! 形状与 [`crate::service`] 门面一致。与插件侧入口（`harness_api::proxy::register`）
//! 的关系是：那条路经宿主能力表（[`crate::host`] 的 C 函数）落到同一张表 ——
//! 宿主不是插件、没有能力表，所以这边直连进程内的注册表。
//!
//! # 文件分工
//!
//! - 本文件：门面三件事；
//! - [`registry`]：表（key 是**名字**，同名覆盖）；
//! - [`key`]：名字归一化（`harness:tui` 与 `tui` 等价）；
//! - [`tui`]：内置实现，由 `main.rs` 直接注册（加一种内置方式 = 加一个文件 + 注册一行）。

pub(crate) mod key;
pub(crate) mod registry;
pub(crate) mod tui;

use harness_api::RawService;
use harness_api::proxy::{Proxy, ProxyIdentity};

use self::registry::{Outcome, PROXY_REGISTRY};

/// 注册一个启动代理（宿主侧，目前只给内置代理用）。
///
/// 按**名字**落表：同名时后者覆盖前者，覆盖会记一条警告。
pub fn register<P: Proxy + ProxyIdentity + 'static>(proxy: &'static P) {
    // 必须先 unsize 成 `&dyn Proxy` 再存：存进去的是胖指针，取出来也是 `dyn Proxy`。
    // 直接 `store(proxy)` 会存成 `&P`（瘦指针），取出时就成了类型混淆（实测会段错误）。
    let erased: &'static dyn Proxy = proxy;

    insert(
        P::NAME.name(),
        RawService::store(erased),
        &P::NAME.to_string(),
    );
}

/// 取回指定启动方式的代理：`tui` 与 `harness:tui` 等价。
///
/// 找不到返回 `None` —— 含义是「没注册过」，不是「名字解析失败」。
pub fn get(kind: &str) -> Option<&'static dyn Proxy> {
    let name = key::name_of(kind)?;
    let raw = PROXY_REGISTRY.lock().unwrap().get(name);

    unsafe { raw.load::<dyn Proxy>() }
}

/// 已注册的启动方式名字（已排序），用于日志与「可用启动方式」提示。
pub fn names() -> Vec<String> {
    PROXY_REGISTRY.lock().unwrap().names()
}

/// 落表 + 覆盖警告。
///
/// 宿主门面与插件侧的 C 函数共用这一处，避免注册规则在两处各写一遍。
pub(crate) fn insert(name: &str, handle: RawService, origin: &str) {
    let outcome = PROXY_REGISTRY
        .lock()
        .unwrap()
        .register(name, handle, origin);

    if let Outcome::Replaced { previous } = outcome {
        println!("[宿主] proxy 覆盖注册：{name}（{origin} 覆盖了 {previous}）");
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Web;

    impl Proxy for Web {
        fn start(&self) {}
    }

    impl ProxyIdentity for Web {
        const NAME: harness_api::NamespacedKey = harness_api::NamespacedKey::new("hello", "web");
    }

    static WEB: Web = Web;

    #[test]
    fn full_identity_and_bare_name_resolve_to_the_same_proxy() {
        register(&WEB);

        assert!(get("hello:web").is_some(), "完整身份应当能取回");
        assert!(get("web").is_some(), "短名应当能取回同一个代理");
        assert!(names().contains(&"web".to_string()), "表里的 key 是名字");
    }

    #[test]
    fn builtin_tui_is_registered_by_main_and_resolvable() {
        register(&tui::TUI);

        assert!(get("tui").is_some(), "短名应当能取回内置代理");
        assert!(get("harness:tui").is_some(), "完整身份等价");
    }

    #[test]
    fn unknown_name_is_none() {
        assert!(get("missing").is_none());
        assert!(get("").is_none(), "空名字不是合法身份");
    }

    #[test]
    fn registered_proxy_can_actually_be_called() {
        register(&WEB);

        let proxy = get("web").expect("刚注册的代理应当能取回");

        // 真的调用一次：存取类型不一致（瘦指针 vs 胖指针）时这里会段错误，
        // 比 `is_some()` 更能兜住类型擦除的配对错误。
        proxy.start();
    }
}
