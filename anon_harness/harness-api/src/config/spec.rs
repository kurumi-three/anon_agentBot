//! 一个受管理条目的声明（文件或目录）。

use std::borrow::Cow;

use crate::NamespacedKey;

/// 条目类型。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EntryKind {
    /// 文件：可读、可写、可追加。
    File,
    /// 目录：`ensure` 时创建，取路径时不创建。
    Directory,
}

/// 一个受管理条目的声明：**身份 + 相对路径 + 类型 + 首次生成的内容**。
///
/// 路径相对于「归属者目录」：
///
/// - 命名空间为 `harness` → 数据目录根（宿主的条目）；
/// - 其他命名空间 → `plugins/<命名空间>/`（插件自己的条目）。
///
/// 归属由 [`NamespacedKey`] 的命名空间决定，不需要额外的注册者身份。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FileSpec {
    /// 条目身份。
    pub id: NamespacedKey,
    /// 归属者目录下的相对路径。
    pub path: &'static str,
    /// 文件还是目录。
    pub kind: EntryKind,
    /// 首次生成的内容；`None` 表示不由框架生成。
    pub default: Option<Cow<'static, str>>,
}

impl FileSpec {
    /// 声明一个文件；默认不生成内容（日志、缓存类）。
    pub const fn file(id: NamespacedKey, path: &'static str) -> Self {
        Self {
            id,
            path,
            kind: EntryKind::File,
            default: None,
        }
    }

    /// 声明一个目录。
    pub const fn directory(id: NamespacedKey, path: &'static str) -> Self {
        Self {
            id,
            path,
            kind: EntryKind::Directory,
            default: None,
        }
    }

    /// 声明首次运行要写入的内容（只对文件有意义）。
    ///
    /// 已存在时**绝不覆盖**；插件可以用 `include_str!` 把默认内容编进自己的动态库。
    ///
    /// 内容是运行期拼出来的（如配置模板）时用它；编译期常量用 [`seeded`](Self::seeded)。
    pub fn with_default(mut self, text: impl Into<Cow<'static, str>>) -> Self {
        self.default = Some(text.into());
        self
    }

    /// 声明一个**带种子内容**的文件（`const` 版本：内容必须是编译期常量）。
    ///
    /// 典型用法是把源码仓库里的默认文本编进二进制：
    ///
    /// ```text
    /// pub const AGENT_DEFAULT: FileSpec = FileSpec::seeded(
    ///     NamespacedKey::new("harness", "agent-default"),
    ///     "agents/default.md",
    ///     include_str!("../../resources/prompts/agents/default.md"),
    /// );
    /// ```
    pub const fn seeded(id: NamespacedKey, path: &'static str, text: &'static str) -> Self {
        Self {
            id,
            path,
            kind: EntryKind::File,
            default: Some(Cow::Borrowed(text)),
        }
    }
}
