//! 画面：左栏（对话记录 + 输入框）、右栏（信息栏）。
//!
//! 渲染只读状态，例外是"只有画的那一刻才知道"的几处回填：滚动收敛、对话区行数、
//! 输入框区域与折行宽度（鼠标点击与光标移动都要用）。

use ratatui::Frame;
use ratatui::buffer::Buffer;
use ratatui::layout::{Constraint, Layout, Position, Rect};
use ratatui::style::{Color, Modifier, Style};
use ratatui::text::{Line, Span};
use ratatui::widgets::{Block, BorderType, Borders, Clear, Padding, Paragraph, Wrap};
use unicode_width::{UnicodeWidthChar, UnicodeWidthStr};

use super::app::{App, Role};
use super::markdown::Cache;
use super::overlay::{Approval, Filter, Overlay, Palette, Params, Picker, Question};

/// 左栏占整屏的百分比，其余给信息栏。
const LEFT_COLUMN_PERCENT: u16 = 70;
/// 输入区默认内容行数：太矮不好写多行，太高又白占对话区。
const INPUT_MIN_ROWS: u16 = 3;
/// 输入区内容行数上限：再多也在框内尾随滚动。
const INPUT_MAX_ROWS: u16 = 8;
/// 输入框上下边框占的行数。
const INPUT_BORDER_ROWS: u16 = 2;
/// 对话块前缀的显示宽度，正文据此左对齐。
const PREFIX_WIDTH: usize = 5;
/// 面板之间的间隙：不留缝的话边框会连成一片。
const PANEL_GAP: u16 = 1;
/// 内容与边框的左右边距。
const PANEL_PADDING_X: u16 = 1;
/// 无边框面板的左右边距：补一格顶替边框，让各面板文字左对齐。
const BORDERLESS_PADDING_X: u16 = PANEL_PADDING_X + 1;
/// 色块左右内缩列数：色块不贴面板边缘。
const BACKGROUND_INSET_X: u16 = 1;
/// 用户消息块的底色。
const USER_BLOCK_BG: Option<Color> = Some(Color::Rgb(44, 47, 56));
/// 输入框底色：`None` = 跟随终端背景。
const INPUT_BG: Option<Color> = None;

const CHAT_BORDERS: Borders = Borders::NONE;
const INPUT_BORDERS: Borders = Borders::ALL;
const INFO_BORDERS: Borders = Borders::ALL;

pub fn draw(frame: &mut Frame, app: &mut App, cache: &mut Cache) {
    let [left, right] = Layout::horizontal([
        Constraint::Percentage(LEFT_COLUMN_PERCENT),
        Constraint::Fill(1),
    ])
    .spacing(PANEL_GAP)
    .areas(frame.area());

    let [chat, input] = Layout::vertical([
        Constraint::Fill(1),
        Constraint::Length(input_height(app, left.width)),
    ])
    .spacing(PANEL_GAP)
    .areas(left);

    draw_chat(frame, app, cache, chat);
    // 有叠层时底层输入框不能抢光标
    draw_input(frame, app, input, app.overlays.is_empty());
    draw_info(frame, app, right);

    draw_overlays(frame, app);
}

/// 一个叠层的绘制结果：屏幕矩形（蒙版要避开它）+ 输入光标。
struct OverlayLayout {
    area: Rect,
    cursor: Option<Position>,
}

/// 叠层画在最后：`Clear` 清掉底色，再画居中面板。栈顶接收输入，光标也归它。
///
/// 画完之后给**弹窗以外**的区域压一层蒙版：ratatui 没有 alpha，所谓"半透明"
/// 就是把每个 cell 的前景压灰、背景压深，弹窗矩形本身跳过。
fn draw_overlays(frame: &mut Frame, app: &mut App) {
    let area = frame.area();
    let top = app.overlays.len().saturating_sub(1);
    let mut layout = None;

    for (index, overlay) in app.overlays.iter_mut().enumerate() {
        let current = draw_overlay(frame, overlay, area);

        if index == top {
            layout = Some(current);
        }
    }

    let Some(layout) = layout else {
        return;
    };

    dim_outside(frame.buffer_mut(), layout.area);

    if let Some(cursor) = layout.cursor {
        frame.set_cursor_position(cursor);
    }
}

/// 画一个叠层。
fn draw_overlay(frame: &mut Frame, overlay: &mut Overlay, area: Rect) -> OverlayLayout {
    match overlay {
        Overlay::Palette(palette) => draw_palette(frame, palette, area),
        Overlay::Picker(picker) => draw_picker(frame, picker, area),
        Overlay::Params(params) => draw_params(frame, params, area),
        Overlay::Approval(approval) => draw_approval(frame, approval, area),
        Overlay::Question(question) => draw_question(frame, question, area),
    }
}

/// 输入区高度（含边框）：默认 3 行内容，随内容增长但有上限。
fn input_height(app: &App, width: u16) -> u16 {
    let rows = app.editor.lines(inner_width(width)).len() as u16;

    rows.clamp(INPUT_MIN_ROWS, INPUT_MAX_ROWS) + INPUT_BORDER_ROWS
}

/// 对话记录：折行后按滚动偏移取可见窗口。
fn draw_chat(frame: &mut Frame, app: &mut App, cache: &mut Cache, area: Rect) {
    let block = panel(" 对话 ", CHAT_BORDERS);
    let inner = block.inner(area);
    let body = body(app, cache, inner.width);
    let viewport = inner.height;
    let limit = (body.lines.len() as u16).saturating_sub(viewport);

    // 跟随与滚动的收敛点：视口高度只有这里知道
    if app.follow {
        app.scroll = limit;
    } else if app.scroll >= limit {
        app.scroll = limit;
        app.follow = true;
    }

    app.viewport = viewport;
    app.body_rows = body.lines.len() as u16;

    let paragraph = Paragraph::new(body.lines)
        .block(block)
        .scroll((app.scroll, 0));

    frame.render_widget(paragraph, area);

    paint(
        frame.buffer_mut(),
        background_band(area),
        &body.spans,
        app.scroll,
    );
}

/// 输入框：折行后的内容 + 光标（光标行始终可见）。
fn draw_input(frame: &mut Frame, app: &mut App, area: Rect, interactive: bool) {
    let block = panel(" 输入 ", INPUT_BORDERS)
        .border_style(Style::new().fg(Color::Gray))
        .style(background_style(INPUT_BG))
        .title_bottom(
            Line::from(" Enter 发送 · Alt+Enter 换行 · Ctrl+P 命令 · Esc 清空 · Ctrl+C 退出 ")
                .right_aligned(),
        );

    let inner = block.inner(area);
    frame.render_widget(block, area);

    let rows = app.editor.lines(inner.width as usize);
    let (cursor_row, cursor_column) = app.editor.cursor_position(&rows);
    let visible = inner.height as usize;
    let first = cursor_row.saturating_sub(visible.saturating_sub(1));

    let lines: Vec<Line> = rows
        .iter()
        .skip(first)
        .take(visible)
        .map(|row| Line::from(row.text.clone()))
        .collect();

    frame.render_widget(Paragraph::new(lines), inner);

    // 文本写完之后再补刷一次：中文后面的填充格才不会漏底色
    frame
        .buffer_mut()
        .set_style(inner, background_style(INPUT_BG));

    // 鼠标点击与光标移动要按屏幕坐标反查位置，这里把它们回写
    app.input_area = inner;
    app.input_width = inner.width;
    app.input_scroll = first as u16;

    let shown = cursor_row - first;

    if !interactive || shown >= visible {
        return;
    }

    frame.set_cursor_position(Position::new(
        inner.x + cursor_column.min(inner.width.saturating_sub(1)),
        inner.y + shown as u16,
    ));
}

/// 信息栏：模型、一轮的进行与结果。
fn draw_info(frame: &mut Frame, app: &App, area: Rect) {
    let status = if app.status.is_empty() {
        "（暂无状态）"
    } else {
        app.status.as_str()
    };

    let lines = vec![
        Line::from("信息栏").style(Style::new().fg(Color::Gray).add_modifier(Modifier::BOLD)),
        Line::default(),
        Line::from(Span::styled(
            status.to_string(),
            Style::new().fg(Color::DarkGray),
        )),
    ];

    let paragraph = Paragraph::new(lines)
        .block(panel(" 信息 ", INFO_BORDERS))
        .wrap(Wrap { trim: true });

    frame.render_widget(paragraph, area);
}

/// 一个对话块占用的行区间（`[start, start + len)`），给整行底色用。
struct BlockSpan {
    role: Role,
    start: usize,
    len: usize,
}

struct Body {
    lines: Vec<Line<'static>>,
    spans: Vec<BlockSpan>,
}

/// 对话块 → 折行后的文本行 + 行区间。
///
/// 助手与思考块交给 [`markdown`](super::markdown) 排版（它会按宽度折行、自己带样式）；
/// 用户输入与工具输出是"原文"，只做按宽折行，免得路径 / JSON 被重新解释。
fn body(app: &App, cache: &mut Cache, width: u16) -> Body {
    let text_width = (width as usize).saturating_sub(PREFIX_WIDTH);
    let mut lines: Vec<Line<'static>> = Vec::new();
    let mut spans = Vec::new();

    for index in 0..app.blocks.len() {
        let block = &app.blocks[index];
        let start = lines.len();

        if uses_markdown(block.role) {
            for (offset, line) in cache
                .lines(index, block.role, &block.text, text_width)
                .iter()
                .enumerate()
            {
                let head = if offset == 0 {
                    prefix(block.role)
                } else {
                    Span::raw(" ".repeat(PREFIX_WIDTH))
                };

                let mut row = vec![head];
                row.extend(line.spans.iter().cloned());

                lines.push(Line::from(row));
            }
        } else {
            for (offset, text) in wrap(&block.text, text_width).into_iter().enumerate() {
                let head = if offset == 0 {
                    prefix(block.role)
                } else {
                    // 续行缩进到正文左边界
                    Span::raw(" ".repeat(PREFIX_WIDTH))
                };

                lines.push(Line::from(vec![
                    head,
                    Span::styled(text, body_style(block.role)),
                ]));
            }
        }

        spans.push(BlockSpan {
            role: block.role,
            start,
            len: lines.len() - start,
        });
        lines.push(Line::default()); // 块间留白：不属于任何块，不铺底色
    }

    Body { lines, spans }
}

/// 哪些角色按 Markdown 排版：模型写的正文是 Markdown，其余是"原文"。
fn uses_markdown(role: Role) -> bool {
    matches!(role, Role::Assistant | Role::Reasoning)
}

/// 按显示宽度折行（CJK 占两列）；显式换行也在这里切开。
fn wrap(text: &str, width: usize) -> Vec<String> {
    let width = width.max(1);
    let mut lines = Vec::new();

    for source in text.split('\n') {
        let mut current = String::new();
        let mut used = 0;

        for ch in source.chars() {
            let char_width = ch.width().unwrap_or(0);

            if used + char_width > width && !current.is_empty() {
                lines.push(std::mem::take(&mut current));
                used = 0;
            }

            current.push(ch);
            used += char_width;
        }

        lines.push(current);
    }

    lines
}

/// 给需要底色的块整行刷底色（只刷可见部分）。
fn paint(buffer: &mut Buffer, band: Rect, spans: &[BlockSpan], scroll: u16) {
    for span in spans {
        let Some(background) = block_background(span.role) else {
            continue;
        };

        let style = Style::new().bg(background);

        for offset in 0..span.len {
            let Some(visible) = (span.start + offset).checked_sub(scroll as usize) else {
                continue; // 滚出视口上方
            };

            if visible >= band.height as usize {
                break; // 滚出视口下方
            }

            buffer.set_style(
                Rect::new(band.x, band.y + visible as u16, band.width, 1),
                style,
            );
        }
    }
}

/// 色块横向铺满的范围：面板左右各内缩 [`BACKGROUND_INSET_X`] 列。
fn background_band(area: Rect) -> Rect {
    Rect {
        x: area.x.saturating_add(BACKGROUND_INSET_X),
        y: area.y,
        width: area
            .width
            .saturating_sub(BACKGROUND_INSET_X.saturating_mul(2)),
        height: area.height,
    }
}

fn block_background(role: Role) -> Option<Color> {
    match role {
        Role::User => USER_BLOCK_BG,
        _ => None,
    }
}

fn background_style(background: Option<Color>) -> Style {
    match background {
        Some(color) => Style::new().bg(color),
        None => Style::new(),
    }
}

/// 角色前缀：按显示宽度补齐到 [`PREFIX_WIDTH`]，让正文左边界对齐。
fn prefix(role: Role) -> Span<'static> {
    let label = match role {
        Role::User => "你",
        Role::Assistant => "助手",
        Role::Reasoning => "思考",
        Role::Tool => "工具",
        Role::Note => "提示",
    };
    let padding = PREFIX_WIDTH.saturating_sub(label.width());

    Span::styled(
        format!("{label}{}", " ".repeat(padding)),
        role_style(role).add_modifier(Modifier::BOLD),
    )
}

fn role_style(role: Role) -> Style {
    match role {
        Role::User => Style::new().fg(Color::Cyan),
        Role::Assistant => Style::new().fg(Color::Green),
        Role::Reasoning => Style::new().fg(Color::DarkGray),
        Role::Tool => Style::new().fg(Color::Yellow),
        Role::Note => Style::new().fg(Color::DarkGray),
    }
}

fn body_style(role: Role) -> Style {
    match role {
        Role::Note | Role::Reasoning => Style::new()
            .fg(Color::DarkGray)
            .add_modifier(Modifier::ITALIC),
        _ => Style::new(),
    }
}

/// 统一样式的面板：边框 + 左右边距 + 灰标题。
///
/// 边距交给 `Block::padding`，`block.inner()` 会把它算进去，内区只有一处算法。
/// 无边框时连标题一起省掉：ratatui 没有边框也会把标题画在内容区第一行，白占一行。
fn panel(title: impl Into<Line<'static>>, borders: Borders) -> Block<'static> {
    let block = Block::new()
        .borders(borders)
        .border_type(BorderType::Rounded)
        .border_style(Style::new().fg(Color::DarkGray))
        .padding(Padding::horizontal(panel_padding_x(borders)));

    if borders.is_empty() {
        return block;
    }

    block.title(title.into().style(Style::new().fg(Color::Gray)))
}

fn panel_padding_x(borders: Borders) -> u16 {
    if borders.is_empty() {
        BORDERLESS_PADDING_X
    } else {
        PANEL_PADDING_X
    }
}

/// 有边框面板的内容区宽度（左右边框各一列 + 左右边距）。
fn inner_width(width: u16) -> usize {
    width.saturating_sub(2 + PANEL_PADDING_X * 2) as usize
}

/// 叠层居中矩形：先按期望尺寸画，终端不够大就缩到可用区域。
fn centered(area: Rect, width: u16, height: u16) -> Rect {
    let width = width.min(area.width);
    let height = height.min(area.height);

    Rect::new(
        area.x + area.width.saturating_sub(width) / 2,
        area.y + area.height.saturating_sub(height) / 2,
        width,
        height,
    )
}

/// 选中项在可视窗口里的滚动偏移：保证选中行始终可见。
fn selection_offset(selected: usize, visible: usize) -> usize {
    if visible == 0 {
        0
    } else {
        selected.saturating_sub(visible - 1)
    }
}

/// 选中行的样式：反显 + 加粗，`NO_COLOR` 下也能分辨。
fn item_style(selected: bool) -> Style {
    if selected {
        Style::new().add_modifier(Modifier::REVERSED | Modifier::BOLD)
    } else {
        Style::new()
    }
}

/// 按显示宽度截断到一行（超宽补省略号）。
fn one_line(text: &str, max: usize) -> String {
    let mut out = String::new();
    let mut used = 0;

    for ch in text.chars() {
        let width = ch.width().unwrap_or(0);

        if used + width > max {
            out.push('…');
            break;
        }

        if ch == '\n' || ch == '\r' {
            out.push(' ');
        } else {
            out.push(ch);
        }

        used += width;
    }

    out
}

/// 过滤行：空过滤时显示占位文字，光标仍留在行首。
fn filter_line(filter: &Filter, placeholder: &str) -> Line<'static> {
    let prefix = Span::styled(
        "› ",
        Style::new().fg(Color::Cyan).add_modifier(Modifier::BOLD),
    );

    if filter.is_empty() {
        Line::from(vec![
            prefix,
            Span::styled(placeholder.to_string(), Style::new().fg(Color::DarkGray)),
        ])
    } else {
        Line::from(vec![prefix, Span::raw(filter.text())])
    }
}

/// 命令面板 / 后端选择共用的脚注：一条描述 + 一行键位。
fn draw_footer(frame: &mut Frame, area: Rect, description: &str, hints: &str) {
    let width = usize::from(area.width);
    let lines = vec![
        Line::from(Span::styled(
            one_line(description, width),
            Style::new().fg(Color::DarkGray),
        )),
        Line::from(Span::styled(
            one_line(hints, width),
            Style::new().fg(Color::DarkGray),
        )),
    ];

    frame.render_widget(Paragraph::new(lines), area);
}

fn draw_palette(frame: &mut Frame, palette: &Palette, area: Rect) -> OverlayLayout {
    let popup = centered(area, 84, 18);
    frame.render_widget(Clear, popup);

    let block = panel(" 命令 ", Borders::ALL);
    let inner = block.inner(popup);
    frame.render_widget(block, popup);

    let [filter_area, list_area, footer_area] = Layout::vertical([
        Constraint::Length(1),
        Constraint::Fill(1),
        Constraint::Length(2),
    ])
    .areas(inner);

    frame.render_widget(
        Paragraph::new(filter_line(&palette.filter, "输入以过滤命令…")),
        filter_area,
    );

    let items = palette.items();
    let visible = list_area.height as usize;
    let offset = selection_offset(palette.selected, visible);
    let mut lines = Vec::new();

    for (index, command) in items.iter().enumerate().skip(offset).take(visible) {
        let selected = index == palette.selected;
        let style = item_style(selected);

        lines.push(Line::from(vec![
            Span::styled(if selected { "▶ " } else { "  " }, style),
            Span::styled(command.title, style),
        ]));
    }

    frame.render_widget(Paragraph::new(lines), list_area);

    let description = items
        .get(palette.selected)
        .map(|command| command.description)
        .unwrap_or("没有匹配的命令");

    draw_footer(
        frame,
        footer_area,
        description,
        "↑↓ 选择 · Enter 执行 · Esc 关闭",
    );

    OverlayLayout {
        area: popup,
        cursor: Some(Position::new(
            filter_area
                .x
                .saturating_add(2)
                .saturating_add(palette.filter.cursor_width())
                .min(filter_area.right().saturating_sub(1)),
            filter_area.y,
        )),
    }
}

fn draw_picker(frame: &mut Frame, picker: &Picker, area: Rect) -> OverlayLayout {
    let popup = centered(area, 84, 18);
    frame.render_widget(Clear, popup);

    let block = panel(" 模型 / 后端 ", Borders::ALL);
    let inner = block.inner(popup);
    frame.render_widget(block, popup);

    let [filter_area, list_area, footer_area] = Layout::vertical([
        Constraint::Length(1),
        Constraint::Fill(1),
        Constraint::Length(2),
    ])
    .areas(inner);

    frame.render_widget(
        Paragraph::new(filter_line(&picker.filter, "输入以过滤后端…")),
        filter_area,
    );

    let items = picker.items();
    let visible = list_area.height as usize;
    let offset = selection_offset(picker.selected, visible);
    let mut lines = Vec::new();

    for (index, kind) in items.iter().enumerate().skip(offset).take(visible) {
        let selected = index == picker.selected;
        let style = item_style(selected);

        lines.push(Line::from(vec![
            Span::styled(if selected { "▶ " } else { "  " }, style),
            Span::styled(*kind, style),
        ]));
    }

    frame.render_widget(Paragraph::new(lines), list_area);

    draw_footer(
        frame,
        footer_area,
        "装载选中的提供商并切换当前生成模型（失败原因会写进对话记录）",
        "↑↓ 选择 · Enter 加载并切换 · Esc 返回",
    );

    OverlayLayout {
        area: popup,
        cursor: Some(Position::new(
            filter_area
                .x
                .saturating_add(2)
                .saturating_add(picker.filter.cursor_width())
                .min(filter_area.right().saturating_sub(1)),
            filter_area.y,
        )),
    }
}

fn draw_params(frame: &mut Frame, params: &Params, area: Rect) -> OverlayLayout {
    let popup = centered(area, 60, 9);
    frame.render_widget(Clear, popup);

    let block = panel(" 模型参数 ", Borders::ALL);
    let inner = block.inner(popup);
    frame.render_widget(block, popup);

    let [list_area, footer_area] =
        Layout::vertical([Constraint::Fill(1), Constraint::Length(2)]).areas(inner);

    let mut lines = Vec::new();

    for index in 0..params.rows() {
        let selected = index == params.selected;
        let style = item_style(selected);

        lines.push(Line::from(vec![
            Span::styled(if selected { "▶ " } else { "  " }, style),
            Span::styled(format!("{:<8}", Params::title(index)), style),
            Span::styled(
                params.value(index),
                Style::new().fg(if selected { Color::Reset } else { Color::Cyan }),
            ),
        ]));
    }

    frame.render_widget(Paragraph::new(lines), list_area);

    draw_footer(
        frame,
        footer_area,
        "改动立即生效：下一次请求就按新参数走",
        "↑↓ 选行 · ←→ / Tab 改值 · Enter 或 Esc 关闭",
    );

    OverlayLayout {
        area: popup,
        cursor: None,
    }
}

fn draw_approval(frame: &mut Frame, approval: &Approval, area: Rect) -> OverlayLayout {
    let popup = centered(area, 72, 13);
    frame.render_widget(Clear, popup);

    let block = panel(" 工具授权 ", Borders::ALL);
    let mut lines = vec![
        Line::from(vec![
            Span::raw("模型请求执行工具 "),
            Span::styled(
                approval.tool.clone(),
                Style::new().fg(Color::Yellow).add_modifier(Modifier::BOLD),
            ),
        ]),
        Line::from(Span::styled(
            one_line(&approval.arguments, 200),
            Style::new().fg(Color::DarkGray),
        )),
        Line::default(),
    ];

    for (index, label) in ["允许一次", "本次会话总是允许", "拒绝"].iter().enumerate()
    {
        let selected = index == approval.selected;
        let style = item_style(selected);

        lines.push(Line::from(vec![
            Span::styled(if selected { "▶ " } else { "  " }, style),
            Span::styled(*label, style),
        ]));
    }

    lines.push(Line::default());
    lines.push(Line::from(Span::styled(
        "↑↓ 选择 · Enter 确认 · Esc 拒绝 · y / a / n 快捷",
        Style::new().fg(Color::DarkGray),
    )));

    frame.render_widget(Paragraph::new(lines).block(block), popup);

    OverlayLayout {
        area: popup,
        cursor: None,
    }
}

/// 提问弹窗：标题栏写发问方，正文折行，下面按模式画候选列表或输入框。
///
/// 高度按内容估算（正文行数 + 候选行数 + 脚注），终端放不下就缩到可用区域。
fn draw_question(frame: &mut Frame, question: &mut Question, area: Rect) -> OverlayLayout {
    let width = 76.min(area.width.saturating_sub(2)).max(24);
    let inner = inner_width(width);
    // 正文区还要留一行空行
    let text_rows = wrapped_rows(&question.text, inner) + 1;
    let content_rows = if question.free {
        (question.editor.lines(inner).len() as u16).clamp(1, 5)
    } else {
        question.rows() as u16
    };
    let height = (text_rows + content_rows + 4)
        .min(area.height.saturating_sub(2))
        .max(9);

    let popup = centered(area, width, height);
    frame.render_widget(Clear, popup);

    let title = if question.header.is_empty() {
        format!(" 提问 · {} ", question.source)
    } else {
        format!(" 提问 · {} · {} ", question.source, question.header)
    };

    let block = panel(one_line(&title, inner), Borders::ALL);
    let inner_area = block.inner(popup);
    frame.render_widget(block, popup);

    // 正文与输入区的折行宽度一致，中文光标才不会跑偏
    question.width = inner as u16;

    let [text_area, content_area, footer_area] = Layout::vertical([
        Constraint::Length(text_rows),
        Constraint::Fill(1),
        Constraint::Length(2),
    ])
    .areas(inner_area);

    frame.render_widget(
        Paragraph::new(question.text.clone()).wrap(Wrap { trim: false }),
        text_area,
    );

    let cursor = if question.free {
        draw_question_editor(frame, question, content_area)
    } else {
        draw_question_options(frame, question, content_area);
        None
    };

    let hints = if question.free {
        "Enter 提交 · Alt+Enter 换行 · Tab 回到候选 · Esc 跳过"
    } else {
        "↑↓ 选择 · Enter 确认 · Space 多选 · 数字直选 · 直接打字 = 自由输入 · Esc 跳过"
    };

    draw_footer(
        frame,
        footer_area,
        "回答会让模型接着这一轮；跳过则模型改道，本轮不中断",
        hints,
    );

    OverlayLayout {
        area: popup,
        cursor,
    }
}

/// 候选列表：多选带勾选位，末尾固定一行「其他…」。
fn draw_question_options(frame: &mut Frame, question: &Question, area: Rect) {
    let mut lines: Vec<Line> = Vec::with_capacity(question.rows());

    for (index, option) in question.options.iter().enumerate() {
        let selected = index == question.selected;
        let style = item_style(selected);
        let mark = if question.multi {
            if question.marked[index] {
                "[x] "
            } else {
                "[ ] "
            }
        } else {
            ""
        };

        let mut spans = vec![
            Span::styled(if selected { "▶ " } else { "  " }, style),
            Span::styled(format!("{mark}{}. {}", index + 1, option.label), style),
        ];

        if let Some(description) = &option.description {
            spans.push(Span::styled(
                format!("  {description}"),
                if selected {
                    style
                } else {
                    Style::new().fg(Color::DarkGray)
                },
            ));
        }

        lines.push(Line::from(spans));
    }

    let other = question.options.len();
    let selected = question.selected == other;

    lines.push(Line::from(vec![
        Span::styled(if selected { "▶ " } else { "  " }, item_style(selected)),
        Span::styled("其他…（自己输入）", item_style(selected)),
    ]));

    frame.render_widget(Paragraph::new(lines), area);
}

/// 自由输入区：多行编辑 + 真实光标（与命令面板同一套回填方式）。
fn draw_question_editor(frame: &mut Frame, question: &Question, area: Rect) -> Option<Position> {
    let width = usize::from(area.width).max(1);
    let lines = question.editor.lines(width);

    if question.editor.is_empty() {
        frame.render_widget(
            Paragraph::new(Line::from(Span::styled(
                "（输入你的回答）",
                Style::new().fg(Color::DarkGray),
            ))),
            area,
        );

        return Some(Position::new(area.x, area.y));
    }

    let (row, column) = question.editor.cursor_position(&lines);
    let visible = usize::from(area.height).max(1);
    let offset = row.saturating_sub(visible - 1);

    let shown: Vec<Line> = lines
        .iter()
        .skip(offset)
        .take(visible)
        .map(|line| Line::from(line.text.clone()))
        .collect();

    frame.render_widget(Paragraph::new(shown), area);

    Some(Position::new(
        area.x + column.min(area.width.saturating_sub(1)),
        area.y + (row - offset) as u16,
    ))
}

/// 按显示宽度估算折行行数（CJK 占两列），用于给弹窗算高度。
fn wrapped_rows(text: &str, width: usize) -> u16 {
    let width = width.max(1);
    let mut rows = 1;
    let mut used = 0;

    for ch in text.chars() {
        if ch == '\n' {
            rows += 1;
            used = 0;
            continue;
        }

        let char_width = ch.width().unwrap_or(0);

        if used + char_width > width {
            rows += 1;
            used = 0;
        }

        used += char_width;
    }

    rows
}

/// 蒙版底色：弹窗之外统一压到这一层深灰。
const SCRIM_BG: (u8, u8, u8) = (16, 16, 19);
/// 蒙版里终端默认前景色压成这个灰。
const SCRIM_FG: (u8, u8, u8) = (118, 120, 128);

/// 给 `keep` 以外的区域压蒙版：前景压灰、背景压深。
///
/// 终端没有 alpha 合成，所以"半透明"只能是逐 cell 改颜色；弹窗矩形原样保留，
/// 于是弹窗与背景的对比拉开了。叠了两层时，下层弹窗也会被压暗。
fn dim_outside(buffer: &mut Buffer, keep: Rect) {
    let area = buffer.area;
    // NO_COLOR 下 crossterm 会丢掉颜色序列；退化成"暗"属性，至少还能看出层级
    let no_color = std::env::var_os("NO_COLOR").is_some();

    for y in area.y..area.bottom() {
        for x in area.x..area.right() {
            if keep.contains(Position::new(x, y)) {
                continue;
            }

            let Some(cell) = buffer.cell_mut(Position::new(x, y)) else {
                continue;
            };

            if no_color {
                cell.modifier |= Modifier::DIM;
                continue;
            }

            cell.fg = scrim_fg(cell.fg);
            cell.bg = scrim_bg(cell.bg);
        }
    }
}

/// 前景压暗：保留色相，亮度降到 55%；终端默认色换成中性灰。
fn scrim_fg(color: Color) -> Color {
    match rgb(color) {
        Some((r, g, b)) => Color::Rgb(scale(r, 55), scale(g, 55), scale(b, 55)),
        None => Color::Rgb(SCRIM_FG.0, SCRIM_FG.1, SCRIM_FG.2),
    }
}

/// 背景压暗：保留色相，亮度降到 40%；终端默认色换成蒙版底色。
fn scrim_bg(color: Color) -> Color {
    match rgb(color) {
        Some((r, g, b)) => Color::Rgb(scale(r, 40), scale(g, 40), scale(b, 40)),
        None => Color::Rgb(SCRIM_BG.0, SCRIM_BG.1, SCRIM_BG.2),
    }
}

fn scale(value: u8, percent: u16) -> u8 {
    (u16::from(value) * percent / 100) as u8
}

/// 颜色 → RGB；终端默认色与 256 索引色返回 `None`（交给蒙版兜底色）。
///
/// 标准 16 色用 xterm 的近似值，真彩终端上足够还原"原来的色相"。
fn rgb(color: Color) -> Option<(u8, u8, u8)> {
    match color {
        Color::Rgb(r, g, b) => Some((r, g, b)),
        Color::Black => Some((0, 0, 0)),
        Color::Red => Some((128, 0, 0)),
        Color::Green => Some((0, 128, 0)),
        Color::Yellow => Some((128, 128, 0)),
        Color::Blue => Some((0, 0, 128)),
        Color::Magenta => Some((128, 0, 128)),
        Color::Cyan => Some((0, 128, 128)),
        Color::Gray => Some((192, 192, 192)),
        Color::DarkGray => Some((128, 128, 128)),
        Color::LightRed => Some((255, 0, 0)),
        Color::LightGreen => Some((0, 255, 0)),
        Color::LightYellow => Some((255, 255, 0)),
        Color::LightBlue => Some((0, 0, 255)),
        Color::LightMagenta => Some((255, 0, 255)),
        Color::LightCyan => Some((0, 255, 255)),
        Color::White => Some((255, 255, 255)),
        _ => None,
    }
}
