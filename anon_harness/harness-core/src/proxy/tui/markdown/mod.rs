//! Markdown 渲染：助手正文排版成带样式的终端行。
//!
//! 与 `glow`（glamour → ANSI 字符串）、`opencode`（bubbletea + glamour）做的是同一件事，
//! 差异只在出口：那边把结果拼成 ANSI 交给终端，这边交给 ratatui 的 `Buffer`，所以不能
//! 直接抄它们的输出，而是把 pulldown-cmark 的事件映射成 [`Span`]。
//!
//! # 排版纪律
//!
//! - **按显示宽度算**：CJK 占两列，折行优先断在空格，断不开再按字符切（长 URL / 路径）；
//! - **只渲染一次**：缓存键是 `(text, role, width)` 三样，流式增量只重算正在长的那一块；
//! - **不猜内容**：解析不了的事件（HTML、公式、脚注）直接跳过，不把标记当作正文输出。
//!
//! 三个文件各管一件事：本文件（事件 → 逻辑行）、[`wrap`]（逻辑行 → 终端行）、
//! [`table`]（列宽与对齐）。

use pulldown_cmark::{Alignment, CodeBlockKind, Event, HeadingLevel, Options, Parser, Tag, TagEnd};
use ratatui::style::{Color, Modifier, Style};
use ratatui::text::{Line, Span};
use unicode_width::UnicodeWidthStr;

use self::table::GAP;
use self::wrap::{Cell, Segment, to_cells, to_segments};

mod table;
mod wrap;

use super::app::Role;

/// 行内代码的前景色。
const INLINE_CODE_FG: Color = Color::Rgb(222, 194, 126);
/// 代码块正文的颜色。
const CODE_FG: Color = Color::Rgb(205, 210, 220);
/// 代码块框线与语言标签。
const FENCE_FG: Color = Color::Rgb(120, 126, 138);
/// 引用条、列表符号、表格框线、分隔线。
const MARKER_FG: Color = Color::Rgb(128, 134, 148);
/// 链接与图片地址。
const LINK_FG: Color = Color::Rgb(120, 160, 210);

/// 渲染缓存：按块下标存一份，文本或宽度变了才重算。
pub struct Cache {
    width: usize,
    entries: Vec<Option<Entry>>,
}

struct Entry {
    text: String,
    lines: Vec<Line<'static>>,
}

impl Cache {
    pub fn new() -> Self {
        Self {
            width: 0,
            entries: Vec::new(),
        }
    }

    /// 取某一块的渲染结果；`width` 变了整表失效（折行位置全变）。
    pub fn lines(
        &mut self,
        index: usize,
        role: Role,
        text: &str,
        width: usize,
    ) -> &[Line<'static>] {
        if width != self.width {
            self.width = width;
            self.entries.clear();
        }

        if index >= self.entries.len() {
            self.entries.resize_with(index + 1, || None);
        }

        let cached = self.entries[index]
            .as_ref()
            .is_some_and(|entry| entry.text == text);

        if !cached {
            self.entries[index] = Some(Entry {
                text: text.to_string(),
                lines: render(text, role, width),
            });
        }

        self.entries[index]
            .as_ref()
            .map_or(&[][..], |entry| entry.lines.as_slice())
    }
}

impl Default for Cache {
    fn default() -> Self {
        Self::new()
    }
}

/// 一块正文 → 终端行。
///
/// 空块也给一行：界面上要能看到角色前缀，否则"正在等第一个字"时那一块是隐形的。
pub fn render(text: &str, role: Role, width: usize) -> Vec<Line<'static>> {
    if text.trim().is_empty() {
        return vec![Line::default()];
    }

    let options =
        Options::ENABLE_TABLES | Options::ENABLE_STRIKETHROUGH | Options::ENABLE_TASKLISTS;
    let mut builder = Builder::new(role, width.max(1));

    for event in Parser::new_ext(text, options) {
        builder.event(event);
    }

    builder.finish()
}

/// 不同角色用不同基调：助手是正常正文，思考内容是暗色斜体。
fn theme(role: Role) -> Theme {
    match role {
        Role::Reasoning => Theme {
            base: Style::new()
                .fg(Color::DarkGray)
                .add_modifier(Modifier::ITALIC),
            accent: Color::Gray,
        },
        _ => Theme {
            base: Style::new(),
            accent: Color::Green,
        },
    }
}

#[derive(Clone, Copy)]
struct Theme {
    base: Style,
    accent: Color,
}

/// 列表项符号：第一个逻辑行才画，续行只留缩进。
struct Marker {
    text: String,
    /// 符号自身的显示宽度（续行缩进要用）。
    width: usize,
    /// 符号左边的空格（嵌套层级）。
    indent: usize,
}

/// 代码块：先攒文本，结束时统一画框。
struct Code {
    lang: String,
    text: String,
}

/// 表格：先攒行，结束时按最宽的一行定列宽再画。
struct Table {
    alignments: Vec<Alignment>,
    rows: Vec<Vec<String>>,
    head_rows: usize,
    row: Vec<String>,
    cell: String,
}

struct Builder {
    theme: Theme,
    width: usize,
    lines: Vec<Line<'static>>,
    /// 当前逻辑行（还没折行、没加前缀）。
    inline: Vec<Segment>,
    /// 嵌套的行内样式栈（强调 / 加粗 / 链接 / 标题）。
    stack: Vec<Style>,
    /// 引用深度：每层贡献一列 `│ `。
    quote: usize,
    /// 列表栈：有序列表存下一个序号，无序列表存 `None`。
    lists: Vec<Option<u64>>,
    /// 链接 / 图片地址栈：`End` 时补一行地址。
    links: Vec<String>,
    marker: Option<Marker>,
    /// 下一个块之前要不要空行。
    blank: bool,
    code: Option<Code>,
    table: Option<Table>,
}

impl Builder {
    fn new(role: Role, width: usize) -> Self {
        Self {
            theme: theme(role),
            width,
            lines: Vec::new(),
            inline: Vec::new(),
            stack: Vec::new(),
            quote: 0,
            lists: Vec::new(),
            links: Vec::new(),
            marker: None,
            blank: false,
            code: None,
            table: None,
        }
    }

    fn style(&self) -> Style {
        self.stack.last().copied().unwrap_or(self.theme.base)
    }

    fn event(&mut self, event: Event<'_>) {
        match event {
            Event::Start(tag) => self.start(tag),
            Event::End(tag) => self.end(tag),
            Event::Text(text) => self.push(&text),
            Event::Code(text) => self.inline_code(&text),
            Event::SoftBreak => self.push(" "),
            Event::HardBreak => self.flush(),
            Event::Rule => self.rule(),
            Event::TaskListMarker(checked) => self.task_marker(checked),
            // 公式、脚注、HTML 都不排版：宁可少显示，也不把标记当正文
            _ => {}
        }
    }

    fn start(&mut self, tag: Tag<'_>) {
        match tag {
            Tag::Paragraph => {}
            Tag::Heading { level, .. } => {
                let style = self
                    .style()
                    .fg(self.theme.accent)
                    .add_modifier(Modifier::BOLD);

                if matches!(level, HeadingLevel::H1 | HeadingLevel::H2) {
                    self.stack.push(style.add_modifier(Modifier::UNDERLINED));
                    return;
                }

                self.stack.push(style);
            }
            Tag::BlockQuote(_) => {
                self.flush();
                self.quote += 1;
            }
            Tag::CodeBlock(kind) => {
                self.flush();
                let lang = match kind {
                    CodeBlockKind::Fenced(info) => info.trim().to_string(),
                    CodeBlockKind::Indented => String::new(),
                };

                self.code = Some(Code {
                    lang,
                    text: String::new(),
                });
            }
            Tag::List(start) => {
                self.flush();
                self.lists.push(start);
            }
            Tag::Item => {
                self.flush();
                self.begin_item();
            }
            Tag::Emphasis => self.stack.push(self.style().add_modifier(Modifier::ITALIC)),
            Tag::Strong => self.stack.push(self.style().add_modifier(Modifier::BOLD)),
            Tag::Strikethrough => self
                .stack
                .push(self.style().add_modifier(Modifier::CROSSED_OUT)),
            Tag::Link { dest_url, .. } => {
                self.stack
                    .push(self.style().fg(LINK_FG).add_modifier(Modifier::UNDERLINED));
                self.links.push(dest_url.to_string());
            }
            Tag::Image { dest_url, .. } => {
                self.stack
                    .push(self.style().fg(MARKER_FG).add_modifier(Modifier::ITALIC));
                self.links.push(dest_url.to_string());
            }
            Tag::Table(alignments) => {
                self.flush();
                self.table = Some(Table {
                    alignments,
                    rows: Vec::new(),
                    head_rows: 0,
                    row: Vec::new(),
                    cell: String::new(),
                });
            }
            Tag::TableHead | Tag::TableRow => {}
            Tag::TableCell => {
                if let Some(table) = &mut self.table {
                    table.cell.clear();
                }
            }
            _ => {}
        }
    }

    fn end(&mut self, tag: TagEnd) {
        match tag {
            TagEnd::Paragraph => {
                self.flush();
                self.blank = true;
            }
            TagEnd::Heading(_) => {
                self.flush();
                self.stack.pop();
                self.blank = true;
            }
            TagEnd::BlockQuote(_) => {
                self.flush();
                self.quote = self.quote.saturating_sub(1);
                self.blank = true;
            }
            TagEnd::CodeBlock => self.end_code(),
            TagEnd::List(_) => {
                self.flush();
                self.lists.pop();
                self.blank = true;
            }
            TagEnd::Item => self.flush(),
            TagEnd::Emphasis | TagEnd::Strong | TagEnd::Strikethrough => {
                self.stack.pop();
            }
            TagEnd::Link | TagEnd::Image => {
                let url = self.links.pop().unwrap_or_default();
                self.stack.pop();
                self.push_link_url(&url);
            }
            TagEnd::TableHead => self.end_row(true),
            TagEnd::TableRow => self.end_row(false),
            TagEnd::TableCell => {
                if let Some(table) = &mut self.table {
                    let cell = std::mem::take(&mut table.cell);
                    table.row.push(cell);
                }
            }
            TagEnd::Table => self.end_table(),
            _ => {}
        }
    }

    fn finish(mut self) -> Vec<Line<'static>> {
        self.flush();

        while self.lines.last().is_some_and(|line| line.spans.is_empty()) {
            self.lines.pop();
        }

        self.lines
    }

    /// 正文落到哪个容器：表格单元格 > 代码块 > 行内。
    fn push(&mut self, text: &str) {
        if text.is_empty() {
            return;
        }

        if let Some(table) = &mut self.table {
            table.cell.push_str(text);
            return;
        }

        if let Some(code) = &mut self.code {
            code.text.push_str(text);
            return;
        }

        let style = self.style();
        self.inline.push(Segment {
            text: text.to_string(),
            style,
        });
    }

    fn inline_code(&mut self, text: &str) {
        if self.table.is_some() || self.code.is_some() {
            self.push(text);
            return;
        }

        let style = self.style().fg(INLINE_CODE_FG);
        self.inline.push(Segment {
            text: text.to_string(),
            style,
        });
    }

    /// 链接地址跟在正文后面：终端里点不了一点，地址得看得见。
    fn push_link_url(&mut self, url: &str) {
        if url.is_empty() || self.table.is_some() || self.code.is_some() {
            return;
        }

        let text = format!(" ({url})");

        self.inline.push(Segment {
            text,
            style: Style::new().fg(LINK_FG),
        });
    }

    /// 列表项符号按当前层级与序号算：有序列表取下一个号，无序列表用圆点。
    fn begin_item(&mut self) {
        let depth = self.lists.len();
        let symbol = match self.lists.last_mut() {
            Some(Some(next)) => {
                let current = *next;
                *next = current + 1;
                format!("{current}. ")
            }
            _ => "• ".to_string(),
        };

        self.marker = Some(Marker {
            width: symbol.width(),
            text: symbol,
            indent: depth.saturating_sub(1) * 2,
        });
    }

    fn task_marker(&mut self, checked: bool) {
        let Some(marker) = &mut self.marker else {
            return;
        };

        marker.text = if checked { "☑ " } else { "☐ " }.to_string();
        marker.width = marker.text.width();
    }

    /// 当前逻辑行 → 若干终端行：先按宽度折行，再补前缀（引用条 / 列表符号）。
    fn flush(&mut self) {
        if self.inline.is_empty() && self.marker.is_none() {
            return;
        }

        let segments = std::mem::take(&mut self.inline);
        let marker = self.marker.take();

        if self.blank && !self.lines.is_empty() {
            self.lines.push(Line::default());
        }

        self.blank = false;

        let quote = self.quote_spans();
        let hang = marker
            .as_ref()
            .map_or(0, |marker| marker.indent + marker.width);
        let content_width = self.width.saturating_sub(self.quote * 2 + hang).max(1);
        let wrapped = wrap::wrap(to_cells(segments), content_width, true);

        for (index, cells) in wrapped.into_iter().enumerate() {
            let mut spans = quote.clone();

            if index == 0
                && let Some(marker) = &marker
            {
                spans.push(Span::raw(" ".repeat(marker.indent)));
                spans.push(Span::styled(
                    marker.text.clone(),
                    Style::new().fg(MARKER_FG),
                ));
            } else if hang > 0 {
                spans.push(Span::raw(" ".repeat(hang)));
            }

            spans.extend(
                to_segments(cells)
                    .into_iter()
                    .map(|segment| Span::styled(segment.text, segment.style)),
            );

            self.lines.push(Line::from(spans));
        }
    }

    fn rule(&mut self) {
        if self.blank && !self.lines.is_empty() {
            self.lines.push(Line::default());
        }

        self.blank = true;

        let width = self.width.saturating_sub(self.quote * 2).max(1);
        let mut spans = self.quote_spans();
        spans.push(Span::styled("─".repeat(width), Style::new().fg(MARKER_FG)));

        self.lines.push(Line::from(spans));
    }

    /// 代码块：上下框线 + 语言标签 + 按字符折行的正文。
    fn end_code(&mut self) {
        let Some(code) = self.code.take() else {
            return;
        };

        self.flush();

        if self.blank && !self.lines.is_empty() {
            self.lines.push(Line::default());
        }

        self.blank = true;

        let fence = Style::new().fg(FENCE_FG);
        let quote = self.quote_spans();
        let mut top = quote.clone();
        let label = if code.lang.is_empty() {
            "╭".to_string()
        } else {
            format!("╭ {}", code.lang)
        };

        top.push(Span::styled(label, fence));
        self.lines.push(Line::from(top));

        let content_width = self.width.saturating_sub(self.quote * 2 + 2).max(1);
        let style = Style::new().fg(CODE_FG);

        for source in code.text.lines() {
            let cells: Vec<Cell> = source.chars().map(|ch| Cell { ch, style }).collect();

            for cells in wrap::wrap(cells, content_width, false) {
                let mut spans = quote.clone();
                spans.push(Span::styled("│ ", fence));
                spans.extend(
                    to_segments(cells)
                        .into_iter()
                        .map(|segment| Span::styled(segment.text, segment.style)),
                );
                self.lines.push(Line::from(spans));
            }
        }

        let mut bottom = quote;
        bottom.push(Span::styled("╰", fence));
        self.lines.push(Line::from(bottom));
    }

    fn end_row(&mut self, head: bool) {
        let Some(table) = &mut self.table else {
            return;
        };

        let row = std::mem::take(&mut table.row);
        table.rows.push(row);

        if head {
            table.head_rows = table.rows.len();
        }
    }

    /// 表格：列宽取各列最宽内容，整体放不下就压最宽的列。
    fn end_table(&mut self) {
        let Some(table) = self.table.take() else {
            return;
        };

        self.flush();

        if self.blank && !self.lines.is_empty() {
            self.lines.push(Line::default());
        }

        self.blank = true;

        let columns = table.rows.iter().map(Vec::len).max().unwrap_or(0);

        if columns == 0 {
            return;
        }

        let available = self
            .width
            .saturating_sub(self.quote * 2 + GAP * columns.saturating_sub(1))
            .max(1);
        let mut widths = vec![0usize; columns];

        for row in &table.rows {
            for (index, cell) in row.iter().enumerate() {
                widths[index] = widths[index].max(cell.width());
            }
        }

        table::shrink(&mut widths, available);

        let quote = self.quote_spans();

        for (index, row) in table.rows.iter().enumerate() {
            let header = index < table.head_rows;
            let mut spans = quote.clone();

            for (column, width) in widths.iter().enumerate() {
                let cell = row.get(column).map_or("", String::as_str);

                if column > 0 {
                    spans.push(Span::styled(" │ ", Style::new().fg(MARKER_FG)));
                }

                let style = if header {
                    Style::new()
                        .fg(self.theme.accent)
                        .add_modifier(Modifier::BOLD)
                } else {
                    Style::new().fg(MARKER_FG)
                };

                spans.push(Span::styled(
                    table::pad(cell, *width, table.alignments.get(column)),
                    style,
                ));
            }

            table::trim_end(&mut spans);
            self.lines.push(Line::from(spans));

            if header && index + 1 == table.head_rows {
                let mut rule = quote.clone();
                rule.push(Span::styled(
                    "─".repeat(widths.iter().sum::<usize>() + GAP * (columns - 1)),
                    Style::new().fg(MARKER_FG),
                ));
                self.lines.push(Line::from(rule));
            }
        }
    }

    fn quote_spans(&self) -> Vec<Span<'static>> {
        let mut spans = Vec::with_capacity(self.quote);

        for _ in 0..self.quote {
            spans.push(Span::styled("│ ", Style::new().fg(MARKER_FG)));
        }

        spans
    }
}
