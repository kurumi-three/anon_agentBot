use crate::NamespacedKey;
use crate::service::ServiceInterface;

pub trait Proxy: Send + Sync {
    fn name(&self) -> &'static str;

    fn start(&self);
}

/// 启动方式的容器。
pub trait ProxyService: Send + Sync {
    /// `plugin` 是注册来源：插件名，或 core 注册内置方式时的宿主名。
    fn register(&self, proxy: &'static dyn Proxy, plugin: &'static str);

    fn get(&self, name: &str) -> Option<&'static dyn Proxy>;
}

impl ServiceInterface for dyn ProxyService + 'static {
    const NAME: NamespacedKey = NamespacedKey::new("harness", "proxy");
}
