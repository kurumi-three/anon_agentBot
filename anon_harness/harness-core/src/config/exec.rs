//! `sandbox.exec` 段：程序执行的后端选择与限额。

use serde::{Deserialize, Serialize};

use super::error::Problem;

/// 可选的执行后端名；`auto` 按平台链走。
pub const BACKENDS: [&str; 4] = ["auto", "bwrap", "landlock", "windows-acl"];

/// 默认执行超时（毫秒）。
pub const DEFAULT_TIMEOUT_MS: u64 = 30_000;

/// stdout / stderr 各自的默认上限（KiB）。
pub const DEFAULT_OUTPUT_KB: u64 = 256;

/// 程序执行后端的配置（由宿主 `exec` 模块解释，插件接替 `harness:exec` 时按同一约定读）。
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", default)]
pub struct Exec {
    /// 后端选择：`auto` / `bwrap` / `landlock` / `windows-acl`。
    pub backend: String,
    /// 默认执行超时（毫秒）；调用方只能调小，不能放宽。
    pub timeout_ms: u64,
    /// stdout / stderr 各自的上限（KiB）。
    pub output_kb: u64,
}

impl Default for Exec {
    fn default() -> Self {
        Self {
            backend: BACKENDS[0].to_string(),
            timeout_ms: DEFAULT_TIMEOUT_MS,
            output_kb: DEFAULT_OUTPUT_KB,
        }
    }
}

impl Exec {
    /// 形状级校验（不碰文件系统）。
    pub fn validate(&self) -> Vec<Problem> {
        let mut problems = Vec::new();

        if !BACKENDS.contains(&self.backend.as_str()) {
            problems.push(Problem::new(
                "sandbox.exec",
                "backend",
                format!(
                    "取值非法（{}）；可选：{}",
                    self.backend,
                    BACKENDS.join(" / ")
                ),
            ));
        }

        if self.timeout_ms == 0 {
            problems.push(Problem::new(
                "sandbox.exec",
                "timeoutMs",
                "必须大于 0（毫秒）；不写就用默认值",
            ));
        }

        if self.output_kb == 0 {
            problems.push(Problem::new(
                "sandbox.exec",
                "outputKb",
                "必须大于 0（KiB）；不写就用默认值",
            ));
        }

        problems
    }
}
