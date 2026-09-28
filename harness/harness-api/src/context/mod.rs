//! 上下文注入契约。
//!
//! 发请求时除了对话历史，通常还要带上环境信息：当前时间、工作区、项目指令。
//! 「谁提供片段」由 [`ContextSource`] 抽象，「怎么排布、预算不足时丢谁」由 [`ContextBundle`] 负责。
//! 具体来源（时间、工作区、指令文件）实现在 `harness-core`。
//!
//! 与 [`crate::compaction`] 的分工：这里管**注入什么**，那里管**窗口还装不装得下**。

/// 片段在预算不足时的取舍顺序。
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Priority {
    /// 预算不足时最先丢弃。
    Low,
    Normal,
    /// 尽量保留。
    High,
}

/// 一段可注入的上下文。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ContextSection {
    /// 来源标识，用于排错与去重。
    pub source: String,
    /// 小节标题，渲染成 `## 标题`。
    pub title: String,
    pub body: String,
    pub priority: Priority,
}

impl ContextSection {
    /// 普通优先级的片段。
    pub fn new(
        source: impl Into<String>,
        title: impl Into<String>,
        body: impl Into<String>,
    ) -> Self {
        Self {
            source: source.into(),
            title: title.into(),
            body: body.into(),
            priority: Priority::Normal,
        }
    }

    pub fn with_priority(mut self, priority: Priority) -> Self {
        self.priority = priority;
        self
    }

    /// 渲染成注入文本。
    pub fn render(&self) -> String {
        format!("## {}\n{}", self.title, self.body.trim_end())
    }

    /// 渲染后的字符数，用于预算裁剪。
    pub fn char_count(&self) -> usize {
        self.render().chars().count()
    }

    /// 内容是否为空（空片段没有注入价值）。
    pub fn is_empty(&self) -> bool {
        self.body.trim().is_empty()
    }
}

/// 上下文来源。
///
/// 实现者只负责采集：读文件、取时间、查环境。**采集失败不要抛错**——
/// 拿不到某段上下文不该让整次请求失败，返回空即可，由实现自行记录日志。
pub trait ContextSource: Send + Sync {
    /// 来源标识。
    fn name(&self) -> &str;

    /// 采集片段，顺序即注入顺序。
    fn collect(&self) -> Vec<ContextSection>;
}

/// 一次采集的结果。
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ContextBundle {
    sections: Vec<ContextSection>,
}

impl ContextBundle {
    pub fn new() -> Self {
        Self::default()
    }

    /// 追加片段；空片段会被忽略。
    pub fn push(&mut self, section: ContextSection) {
        if section.is_empty() {
            return;
        }

        self.sections.push(section);
    }

    pub fn extend(&mut self, sections: impl IntoIterator<Item = ContextSection>) {
        for section in sections {
            self.push(section);
        }
    }

    pub fn sections(&self) -> &[ContextSection] {
        &self.sections
    }

    pub fn len(&self) -> usize {
        self.sections.len()
    }

    pub fn is_empty(&self) -> bool {
        self.sections.is_empty()
    }

    /// 渲染后的总字符数。
    pub fn char_count(&self) -> usize {
        self.sections.iter().map(ContextSection::char_count).sum()
    }

    /// 按字符预算裁剪：反复丢弃当前优先级最低的片段，直到放得下。
    ///
    /// 片段数量很少，这里用最直白的写法而不是排序重建，保留原有注入顺序。
    pub fn trimmed_to(&self, char_budget: usize) -> Self {
        let mut kept = self.sections.clone();

        while kept.iter().map(ContextSection::char_count).sum::<usize>() > char_budget {
            let Some(index) = lowest_priority_index(&kept) else {
                break;
            };

            kept.remove(index);
        }

        Self { sections: kept }
    }

    /// 渲染成注入文本；没有内容时返回 `None`。
    pub fn render(&self) -> Option<String> {
        if self.sections.is_empty() {
            return None;
        }

        let rendered: Vec<String> = self
            .sections
            .iter()
            .map(ContextSection::render)
            .collect();

        Some(rendered.join("\n\n"))
    }
}

/// 找出优先级最低的片段下标；并列时取靠前的那个。
fn lowest_priority_index(sections: &[ContextSection]) -> Option<usize> {
    sections
        .iter()
        .enumerate()
        .min_by_key(|(index, section)| (section.priority, *index))
        .map(|(index, _)| index)
}
