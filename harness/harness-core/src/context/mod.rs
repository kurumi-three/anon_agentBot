//! 上下文采集实现。
//!
//! 契约在 `harness-api` 的 `context` 模块；这里放具体来源与采集编排。
//! 采集原则：**拿不到就跳过**，任何来源的失败都不能让整次请求失败。

pub mod sources;

use harness_api::context::{ContextBundle, ContextSource};

/// 上下文采集器：持有全部来源，一次采集产出合并结果。
#[derive(Default)]
pub struct ContextCollector {
    sources: Vec<Box<dyn ContextSource>>,
}

impl ContextCollector {
    pub fn new() -> Self {
        Self::default()
    }

    /// 默认装配：时间 → 工作区 → 项目指令。
    ///
    /// `workspace` 是工作区根目录；传 `None` 时只有时间来源。
    pub fn with_defaults(workspace: Option<std::path::PathBuf>) -> Self {
        let mut collector = Self::new();
        collector.register(sources::time::TimeSource::new());

        if let Some(root) = workspace {
            collector.register(sources::instructions::InstructionsSource::default_for(
                root.clone(),
            ));
            collector.register(sources::workspace::WorkspaceSource::new(root));
        }

        collector
    }

    /// 注册一个来源；同名来源后者覆盖前者。
    pub fn register(&mut self, source: impl ContextSource + 'static) -> &mut Self {
        let name = source.name().to_string();
        self.sources.retain(|existing| existing.name() != name);
        self.sources.push(Box::new(source));
        self
    }

    /// 已注册的来源名，按注入顺序。
    pub fn source_names(&self) -> Vec<&str> {
        self.sources.iter().map(|source| source.name()).collect()
    }

    /// 采集全部来源。
    pub fn collect(&self) -> ContextBundle {
        let mut bundle = ContextBundle::new();

        for source in &self.sources {
            bundle.extend(source.collect());
        }

        bundle
    }
}
