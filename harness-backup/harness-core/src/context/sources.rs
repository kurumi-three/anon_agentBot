//! 内置上下文来源。
//!
//! 三个都是 `harness-api` 里 [`ContextSource`] 的实现示例，展示插件该怎么写：
//! 只采集、不报错，拿不到内容就返回空。
//!
//! [`ContextSource`]: harness_api::ContextSource

use std::path::{Path, PathBuf};

use chrono::{Local, Utc};
use harness_api::{ContextFragment, ContextSource};

/// 当前时间。
///
/// 模型不知道「现在」是什么时候，而时间几乎影响每一个判断（今天、最近、还有几天）。
pub struct TimeSource {
    with_utc: bool,
}

impl TimeSource {
    pub fn new() -> Self {
        Self { with_utc: false }
    }

    /// 额外附上 UTC 时间。
    pub fn with_utc(mut self) -> Self {
        self.with_utc = true;
        self
    }
}

impl Default for TimeSource {
    fn default() -> Self {
        Self::new()
    }
}

impl ContextSource for TimeSource {
    fn name(&self) -> &str {
        "time"
    }

    fn collect(&self) -> Vec<ContextFragment> {
        let mut body = Local::now().format("%Y-%m-%d %H:%M:%S %:z").to_string();

        if self.with_utc {
            body.push_str(&format!("\nUTC：{}", Utc::now().format("%Y-%m-%d %H:%M:%S")));
        }

        vec![ContextFragment::new(self.name(), "当前时间", body)]
    }
}

/// 工作区：根目录与当前 Git 分支。
pub struct WorkspaceSource {
    root: PathBuf,
}

impl WorkspaceSource {
    pub fn new(root: impl Into<PathBuf>) -> Self {
        Self { root: root.into() }
    }
}

impl ContextSource for WorkspaceSource {
    fn name(&self) -> &str {
        "workspace"
    }

    fn collect(&self) -> Vec<ContextFragment> {
        let mut lines = vec![format!("根目录：{}", self.root.display())];

        if let Some(branch) = read_git_branch(&self.root) {
            lines.push(format!("Git 分支：{branch}"));
        }

        vec![ContextFragment::new(self.name(), "工作区", lines.join("\n"))]
    }
}

/// 从 `.git/HEAD` 读分支名；不是仓库或分离头指针时返回 `None`。
fn read_git_branch(root: &Path) -> Option<String> {
    let head = std::fs::read_to_string(root.join(".git/HEAD")).ok()?;

    head.trim()
        .strip_prefix("ref: refs/heads/")
        .map(str::to_string)
}

/// 项目指令：把工作区里的约定文件注入提示词。
///
/// 按顺序取第一个存在的文件（`AGENTS.md` → `CLAUDE.md` → `HARNESS.md`）。
pub struct InstructionsSource {
    root: PathBuf,
    max_chars: usize,
}

/// 候选文件名，按优先级排列。
const CANDIDATES: [&str; 3] = ["AGENTS.md", "CLAUDE.md", "HARNESS.md"];

/// 单份指令的字符上限。
const DEFAULT_MAX_CHARS: usize = 8_000;

impl InstructionsSource {
    pub fn new(root: impl Into<PathBuf>) -> Self {
        Self {
            root: root.into(),
            max_chars: DEFAULT_MAX_CHARS,
        }
    }

    /// 调整截断上限。
    pub fn with_max_chars(mut self, max_chars: usize) -> Self {
        self.max_chars = max_chars;
        self
    }

    /// 实际会读取的文件。
    pub fn resolve(&self) -> Option<PathBuf> {
        CANDIDATES
            .iter()
            .map(|name| self.root.join(name))
            .find(|path| path.is_file())
    }
}

impl ContextSource for InstructionsSource {
    fn name(&self) -> &str {
        "instructions"
    }

    fn collect(&self) -> Vec<ContextFragment> {
        let Some(path) = self.resolve() else {
            return Vec::new();
        };

        let Ok(text) = std::fs::read_to_string(&path) else {
            return Vec::new();
        };

        if text.trim().is_empty() {
            return Vec::new();
        }

        let body = format!(
            "（来自 {}）\n{}",
            path.display(),
            truncate(&text, self.max_chars)
        );

        vec![ContextFragment::new(self.name(), "项目指令", body)]
    }
}

/// 按字符截断，并注明被截掉多少。
fn truncate(text: &str, max_chars: usize) -> String {
    let total = text.chars().count();

    if total <= max_chars {
        return text.trim_end().to_string();
    }

    let head: String = text.chars().take(max_chars).collect();
    format!("{}…（已截断，原文件 {total} 字符）", head.trim_end())
}
