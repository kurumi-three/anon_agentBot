//! 工作区上下文：根目录与当前 Git 分支。
//!
//! 只读取，不做任何写操作；拿不到就少给一行，不产出空片段。

use std::path::{Path, PathBuf};

use harness_api::context::{ContextSection, ContextSource};

/// 工作区来源。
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

    fn collect(&self) -> Vec<ContextSection> {
        let mut lines = vec![format!("根目录：{}", self.root.display())];

        if let Some(branch) = read_git_branch(&self.root) {
            lines.push(format!("Git 分支：{branch}"));
        }

        vec![ContextSection::new(self.name(), "工作区", lines.join("\n"))]
    }
}

/// 从 `.git/HEAD` 读分支名。
///
/// 不是仓库、或是分离头指针（HEAD 里直接是提交号）、或 `.git` 是文件（worktree / 子模块）时
/// 都返回 `None`——这些情况都不值得报错。
fn read_git_branch(root: &Path) -> Option<String> {
    let head = std::fs::read_to_string(root.join(".git/HEAD")).ok()?;
    let head = head.trim();

    head.strip_prefix("ref: refs/heads/").map(str::to_string)
}
