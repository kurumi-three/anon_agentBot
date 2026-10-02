use crate::plugin::service::ServiceProvider;

pub struct PluginService;

impl ServiceProvider for PluginService {
    fn name(&self) -> String {
        "PluginService".to_string()
    }
}

pub mod service {
    use std::collections::HashMap;
    use std::sync::Arc;

    pub trait ServiceProvider {
        fn name(&self) -> String;
    }

    pub struct Service {
        services: HashMap<String, Arc<dyn ServiceProvider>>,
    }

    impl Service {
        pub fn new() -> Self {
            Self {
                services: HashMap::new(),
            }
        }

        pub fn register<T: ServiceProvider + 'static>(&mut self, provider: T) {
            self.services.insert(provider.name(), Arc::new(provider));
        }

        pub fn get(&self, name: &str) -> Option<&Arc<dyn ServiceProvider>> {
            self.services.get(name)
        }
    }
}
