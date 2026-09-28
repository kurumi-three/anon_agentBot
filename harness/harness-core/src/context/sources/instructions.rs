//! 项目指令上下文：把工作区里的指令文件注入提示词。
//!
//! 按顺序找第一个存在的候选文件（`AGENTS.md` → `CLAUDE.md` → `HARNESS.md`）。
//! 内容超长时在字符层面截断并注明——一条指令文件不该独占整个上下文窗口。

use std::path::{Path, PathBuf};

use harness_api::context::{ContextSection, ContextSource, Priority};

/// 候选文件名，按优先级排列。
const CANDIDATES: [&str; 3] = ["AGENTS.md", "CLAUDE.md", "HARNESS.md"];

/// 单份指令的字符上限。
const MAX_CHARS: usize = 8_000;

/// 项目指令来源。
pub struct InstructionsSource {
    /// 已确定的指令文件；为 `None` 时在 `root` 下按候选名查找。
    file: Option<PathBuf>,
    root: PathBuf,
    max_chars: usize,
}

impl InstructionsSource {
    /// 在给定工作区根目录下按候选名查找。
    pub fn default_for(root: impl Into<PathBuf>) -> Self {
        Self {
            file: None,
            root: root.into(),
            max_chars: MAX_CHARS,
        }
    }

    /// 指定确切的指令文件。
    pub fn from_file(path: impl Into<PathBuf>) -> Self {
        let path = path.into();
        let root = path
            .parent()
            .map(Path::to_path_buf)
            .unwrap_or_else(|| PathBuf::from("."));

        Self {
            file: Some(path),
            root,
            max_chars: MAX_CHARS,
        }
    }

    /// 调整单份指令的字符上限。
    pub fn with_max_chars(mut self, max_chars: usize) -> Self {
        self.max_chars = max_chars;
        self
    }

    /// 找到实际使用的指令文件。
    pub fn resolve(&self) -> Option<PathBuf> {
        if let Some(file) = self.file.as_ref() {
            return file.is_file().then(|| file.clone());
        }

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

    fn collect(&self) -> Vec<ContextSection> {
        let Some(path) = self.resolve() else {
            return Vec::new();
        };

        let Ok(text) = std::fs::read_to_string(&path) else {
            return Vec::new();
        };

        if text.trim().is_empty() {
            return Vec::new();
        }

        let body = truncate(&text, self.max_chars);
        let body = format!("（来自 {}）\n{}", path.display(), body);

        vec![
            ContextSection::new(self.name(), "项目指令", body).with_priority(Priority::High),
        ]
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
