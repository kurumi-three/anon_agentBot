//! 执行限额：从 `config.json` 的 `sandbox.exec` 段派生。
//!
//! 两条纪律：
//!
//! 1. **配置是上限**：调用方可以调小超时 / 输出上限，不能放大；
//! 2. **配置本身也封顶**：写错成天文数字时按硬上限夹住，避免一次调用挂死工具层
//!    或把内存吃光。
//!
//! 首版不把执行配置做成服务：宿主读一次配置、探测一次后端，之后沿用同一份。
//! 插件若接替 `harness:exec`，按 `HARNESS_HOME` 约定自己读配置即可。

use std::time::Duration;

use crate::config::exec::Exec;

/// 超时硬上限：一小时。
pub const MAX_TIMEOUT_MS: u64 = 3_600_000;

/// 输出硬上限：64 MiB（stdout / stderr 各自）。
pub const MAX_OUTPUT_KB: u64 = 64 * 1024;

/// 一次执行的生效配置（已夹到合法区间）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ExecutionSettings {
    backend: String,
    timeout_ms: u64,
    output_kb: u64,
}

impl ExecutionSettings {
    /// 从配置段构造；所有数值在这里夹一次，后面不再检查。
    pub fn from_config(section: &Exec) -> Self {
        Self {
            backend: section.backend.clone(),
            timeout_ms: section.timeout_ms.clamp(1, MAX_TIMEOUT_MS),
            output_kb: section.output_kb.clamp(1, MAX_OUTPUT_KB),
        }
    }

    /// 配置里选的后端名（`auto` / `bwrap` / `landlock` / `windows-acl`）。
    pub fn backend(&self) -> &str {
        &self.backend
    }

    /// 超时上限。
    pub fn timeout_cap(&self) -> Duration {
        Duration::from_millis(self.timeout_ms)
    }

    /// 输出上限（字节，stdout / stderr 各自）。
    pub fn output_cap(&self) -> usize {
        self.output_kb as usize * 1024
    }

    /// 本次调用的超时：只能收紧，不能放大；0 表示用上限。
    pub fn effective_timeout(&self, requested: Duration) -> Duration {
        if requested.is_zero() {
            return self.timeout_cap();
        }

        requested.min(self.timeout_cap())
    }

    /// 本次调用的输出上限：同样只能收紧；0 表示用上限。
    pub fn effective_output_limit(&self, requested: usize) -> usize {
        if requested == 0 {
            return self.output_cap();
        }

        requested.min(self.output_cap())
    }
}
