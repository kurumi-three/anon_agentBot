//! `AppState` → 画面。
//!
//! 布局对照 opencode：**左栏上下**（上=对话记录，下=输入框），**右栏**为信息栏。
//! 右栏渲染 reducer 写入的状态（在位的模型、轮次进度、用量与失败原因），不动布局骨架。
//!
//! 观感都在本文件顶部的常量里调：内容与边框的边距（[`PANEL_PADDING_X`]）、
//! 各元素的背景色（[`USER_BLOCK_BG`] / [`INPUT_BG`]）、面板间隙（[`PANEL_GAP`]）、
//! 各面板的边框（[`CHAT_BORDERS`] / [`INPUT_BORDERS`] / [`INFO_BORDERS`]）。
//! 背景色是 `Option<Color>`：改 `None` 即跟随终端背景（旧终端不支持真彩时用得上）。
//!
//! 渲染只读状态，例外有两处，都是"只有渲染时才知道"的信息：滚动偏移的收敛
//! 与鼠标点击要用到的输入框区域（见 [`draw_chat`] / [`draw_input`]）。

use ratatui::Frame;
use ratatui::buffer::Buffer;
use ratatui::layout::{Constraint, Layout, Position, Rect};
use ratatui::style::{Color, Modifier, Style};
use ratatui::text::{Line, Span};
use ratatui::widgets::{Block, BorderType, Borders, Padding, Paragraph, Wrap};
use unicode_width::UnicodeWidthStr;

use super::app::{AppState, Role};
use super::wrap;

/// 左栏占整屏的百分比，其余给右栏信息栏。
const LEFT_COLUMN_PERCENT: u16 = 70;
/// 输入区默认显示的内容行数：太矮不好写多行，太高又白占对话区。
const INPUT_MIN_ROWS: u16 = 3;
/// 输入区内容行数的上限：再多也在框内尾随滚动，不吞掉对话区。
const INPUT_MAX_ROWS: u16 = 8;
/// 输入框上下边框占的行数（保留边框时为 2）。
const INPUT_BORDER_ROWS: u16 = 2;
/// 对话块前缀的显示宽度，正文据此左对齐。
const PREFIX_WIDTH: usize = 5;
/// 面板之间的间隙（列 / 行）：不留缝的话三个边框会连成一片，两栏分不出来。
const PANEL_GAP: u16 = 1;
/// 内容与边框的左右边距：内容不贴边，读起来松快些（上下边距保持 0，不浪费行）。
const PANEL_PADDING_X: u16 = 1;
/// 无边框面板的左右边距：额外补 1 格，顶替边框占掉的那一列，
/// 这样**去框面板的内容与有框面板的内容仍然左右对齐**（见 [`panel`]）。
const BORDERLESS_PADDING_X: u16 = PANEL_PADDING_X + 1;
/// 色块左右各内缩的列数：色块不贴面板边缘，而是与"若有边框"时那圈内部区域对齐 ——
/// 于是消息色块与输入框色块的内容边界完全一致，看起来才齐整。
const BACKGROUND_INSET_X: u16 = 1;
/// 用户消息块的底色：整行铺满，用来把"我说的话"与助手正文分开。
const USER_BLOCK_BG: Option<Color> = Some(Color::Rgb(44, 47, 56));
/// 输入框的底色：`None` = 跟随终端背景（当前取此，配合边框已经足够区分输入区）。
const INPUT_BG: Option<Color> = None;

/// 各面板的边框：**内容区（对话记录）无边框**，交给底色与留白分区；
/// 输入框与信息栏保留边框。
///
/// 想给某个面板去框、或只留某几条边（如只要一条上分隔线）可以改这三个常量
/// （`Borders::TOP` / `Borders::LEFT` 等），但**不是免费的**：内区尺寸（折行宽度、
/// 输入框高度）目前按「上下左右都有边框」估算，见 `inner_width` 与 `input_height`，
/// 改边框时要一并跟改，否则折行位置与高度会与实际渲染对不上。
const CHAT_BORDERS: Borders = Borders::NONE;
const INPUT_BORDERS: Borders = Borders::ALL;
const INFO_BORDERS: Borders = Borders::ALL;

pub fn draw(frame: &mut Frame, app: &mut AppState) {
    let [left, right] = Layout::horizontal([
        Constraint::Percentage(LEFT_COLUMN_PERCENT),
        Constraint::Fill(1),
    ])
    .spacing(PANEL_GAP)
    .areas(frame.area());

    let input_rows = input_height(app, left.width);
    let [chat, input] = Layout::vertical([Constraint::Fill(1), Constraint::Length(input_rows)])
        .spacing(PANEL_GAP)
        .areas(left);

    draw_chat(frame, app, chat);
    draw_input(frame, app, input);
    draw_info(frame, app, right);
}

/// 输入区高度（含边框）：默认留出 [`INPUT_MIN_ROWS`] 行内容，随内容增长但有上限。
fn input_height(app: &AppState, width: u16) -> u16 {
    let rows = app.editor.visual_lines(inner_width(width)).len() as u16;
    let content = rows.clamp(INPUT_MIN_ROWS, INPUT_MAX_ROWS);

    content + INPUT_BORDER_ROWS
}

/// 画对话记录：把块折成行，按滚动偏移取可见窗口。
fn draw_chat(frame: &mut Frame, app: &mut AppState, area: Rect) {
    let block = panel(" 对话 ", CHAT_BORDERS);
    let inner = block.inner(area);
    let body = chat_body(app, inner.width);
    let viewport = inner.height;
    let max_scroll = (body.lines.len() as u16).saturating_sub(viewport);

    // 跟随与滚动的收敛点：视口高度只有这里知道
    if app.follow {
        app.scroll = max_scroll;
    } else if app.scroll >= max_scroll {
        app.scroll = max_scroll;
        app.follow = true; // 用户已经翻到底部，自动恢复跟随
    }

    app.viewport = viewport;

    let paragraph = Paragraph::new(body.lines)
        .block(block)
        .scroll((app.scroll, 0));

    frame.render_widget(paragraph, area);

    // 底色只能在文本之后刷：ratatui 写宽字符时会 reset 掉后一格，
    // 先铺的底色会被中文一个个打断（实测）。
    //
    // 刷的范围是"面板左右各留一格"的整幅宽度（见 `background_band`），**不是**文字内区：
    // 有色块时，视觉上的对齐参照是色块边缘而不是文字。这样消息色块与输入框色块的
    // 内容边界一致，各自的文字再由 padding 缩进 —— 两级对齐各归其位。
    let band = background_band(area);

    paint_block_backgrounds(frame.buffer_mut(), band, &body.rows, app.scroll);
}

/// 色块横向铺满的范围：面板左右各内缩 [`BACKGROUND_INSET_X`] 列。
///
/// 有边框的面板刚好内缩到边框以内，无边框面板则自己留出同样的边距 ——
/// 两种面板的色块因此**内容边界一致**，不会一个贴边一个缩进。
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

/// 画输入框：内容 + 光标定位（光标行始终可见）。
fn draw_input(frame: &mut Frame, app: &mut AppState, area: Rect) {
    let block = panel(" 输入 ", INPUT_BORDERS)
        .border_style(Style::new().fg(Color::Gray))
        .style(background_style(INPUT_BG))
        .title_bottom(
            Line::from(" Enter 发送 · Alt+Enter 换行 · Esc 清空 · Ctrl+C 退出 ").right_aligned(),
        );

    let inner = block.inner(area);
    frame.render_widget(block, area);

    let rows = app.editor.visual_lines(inner.width as usize);
    let cursor = rows.iter().position(|row| row.cursor);
    let visible_rows = inner.height as usize;

    // 输入区高度有上限：光标跑到框外时整体上移，保证它可见
    let first = cursor.map_or(0, |index| {
        index.saturating_sub(visible_rows.saturating_sub(1))
    });

    let lines: Vec<Line> = rows
        .iter()
        .skip(first)
        .take(visible_rows)
        .map(|row| Line::from(row.text.clone()))
        .collect();

    frame.render_widget(Paragraph::new(lines), inner);

    // 同 [`draw_chat`]：文本写完之后补刷一次，中文后面的填充格才不会漏底色
    frame
        .buffer_mut()
        .set_style(inner, background_style(INPUT_BG));

    // 鼠标点击要按屏幕坐标反查光标位置，所以把内区与框内滚动偏移回写
    app.input_area = inner;
    app.input_scroll = first as u16;

    let Some(index) = cursor else {
        return;
    };

    let shown = index - first;

    if shown >= visible_rows {
        return;
    }

    let column = rows[index].column.min(inner.width.saturating_sub(1));

    frame.set_cursor_position(Position::new(inner.x + column, inner.y + shown as u16));
}

/// 画右栏信息栏：当前接的模型、一轮的进行与结果（状态由 reducer 写）。
fn draw_info(frame: &mut Frame, app: &AppState, area: Rect) {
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

    // 右栏窄：必须折行，否则长文本会被面板边框截断
    let paragraph = Paragraph::new(lines)
        .block(panel(" 信息 ", INFO_BORDERS))
        .wrap(Wrap { trim: true });

    frame.render_widget(paragraph, area);
}

/// 对话区的渲染输入：折行后的文本行 + 每个块占用的行区间。
///
/// 行区间是给底色用的 —— 底色要在文本落盘之后按整行刷（见 [`draw_chat`]）。
struct ChatBody {
    lines: Vec<Line<'static>>,
    rows: Vec<BlockRows>,
}

/// 一个对话块占用的行区间（`[start, start + len)`）。
struct BlockRows {
    role: Role,
    start: usize,
    len: usize,
}

/// 对话块 → 折行后的文本行 + 行区间。
fn chat_body(app: &AppState, width: u16) -> ChatBody {
    let text_width = (width as usize).saturating_sub(PREFIX_WIDTH);
    let mut lines = Vec::new();
    let mut rows = Vec::new();

    for block in &app.blocks {
        let start = lines.len();

        for (index, text) in wrap::lines(&block.text, text_width).into_iter().enumerate() {
            let prefix = if index == 0 {
                prefix(block.role)
            } else {
                // 续行缩进到正文左边界
                Span::raw(" ".repeat(PREFIX_WIDTH))
            };

            lines.push(Line::from(vec![
                prefix,
                Span::styled(text, body_style(block.role)),
            ]));
        }

        rows.push(BlockRows {
            role: block.role,
            start,
            len: lines.len() - start,
        });
        lines.push(Line::default()); // 块间留白：不属于任何块，不铺底色
    }

    ChatBody { lines, rows }
}

/// 给需要底色的块整行刷底色（只刷可见部分）。
fn paint_block_backgrounds(buffer: &mut Buffer, band: Rect, rows: &[BlockRows], scroll: u16) {
    for row in rows {
        let Some(background) = block_background(row.role) else {
            continue;
        };

        let style = Style::new().bg(background);

        for offset in 0..row.len {
            let Some(visible) = (row.start + offset).checked_sub(scroll as usize) else {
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

/// 各角色的底色：目前只有用户消息铺底色，助手正文与旁注跟随终端背景。
fn block_background(role: Role) -> Option<Color> {
    match role {
        Role::User => USER_BLOCK_BG,
        _ => None,
    }
}

/// 背景色常量 → 样式；`None` 表示跟随终端背景。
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
        Role::Note => Style::new().fg(Color::DarkGray),
    }
}

fn body_style(role: Role) -> Style {
    match role {
        Role::Note => Style::new()
            .fg(Color::DarkGray)
            .add_modifier(Modifier::ITALIC),
        _ => Style::new(),
    }
}

/// 统一样式的面板：可配边框、内容留左右边距、暗色线、灰标题。
///
/// 边距交给 `Block::padding`：`block.inner()` 会把它算进去，所以内区只有一处算法。
/// 这里用 [`Padding::horizontal`] 而不是 `Padding::new` —— 后者的参数顺序是
/// `(left, right, top, bottom)`，手写四个数极易把 `right` 当 `top`（踩过：多出的
/// 1 行顶部边距把输入框内容区压成 0 高，表现为"输入正常却看不见文字"）。
///
/// **无边框时连标题一起省掉**：ratatui 即便没有边框也会把标题渲染在内容区第一行，
/// 白白占掉一行，而且没有框线衬托的悬挂标题看着更乱。
fn panel(title: &'static str, borders: Borders) -> Block<'static> {
    let block = Block::new()
        .borders(borders)
        .border_type(BorderType::Rounded)
        .border_style(Style::new().fg(Color::DarkGray))
        .padding(Padding::horizontal(panel_padding_x(borders)));

    if borders.is_empty() {
        return block;
    }

    block.title(Line::from(title).style(Style::new().fg(Color::Gray)))
}

/// 面板的左右边距：无边框面板补一格顶替边框，好让**各面板的文字左对齐**。
fn panel_padding_x(borders: Borders) -> u16 {
    if borders.is_empty() {
        BORDERLESS_PADDING_X
    } else {
        PANEL_PADDING_X
    }
}

/// 内容区宽度（左右边框各一列 + 左右边距）。
fn inner_width(width: u16) -> usize {
    width.saturating_sub(2 + PANEL_PADDING_X * 2) as usize
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::proxy::tui::app::{Action, Block};
    use ratatui::Terminal;
    use ratatui::backend::TestBackend;

    /// 测试用状态：自带一段对话内容 —— 渲染断言需要非空记录，
    /// 而真实状态的对话记录现在完全由事件驱动。
    fn app_with_transcript() -> AppState {
        let mut app = AppState::new();

        app.blocks.push(Block::note(
            "（占位）对话记录区：agent 接线后由事件日志投影渲染。",
        ));
        app.blocks
            .push(Block::user("用户消息占位：用于检查左栏排版与滚动"));
        app.blocks
            .push(Block::assistant("助手消息占位：这里是助手正文的展示位置"));

        app
    }

    /// 把缓冲区拼成逐行文本。
    ///
    /// 宽字符在缓冲区里占两格、第二格是填充空格，直接拼接会得到"对 话"这种假象，
    /// 所以按 symbol 的显示宽度跳过填充格。
    fn screen_text(terminal: &Terminal<TestBackend>) -> String {
        let buffer = terminal.backend().buffer();
        let width = buffer.area.width.max(1) as usize;
        let mut text = String::new();
        let mut filled = 0usize;

        for (index, cell) in buffer.content.iter().enumerate() {
            if filled > 0 {
                filled -= 1;
            } else {
                let symbol = cell.symbol();
                text.push_str(symbol);
                filled = symbol.width().saturating_sub(1);
            }

            if (index + 1) % width == 0 {
                text.push('\n');
            }
        }

        text
    }

    fn render(app: &mut AppState, width: u16, height: u16) -> String {
        let mut terminal = Terminal::new(TestBackend::new(width, height)).unwrap();

        terminal.draw(|frame| draw(frame, app)).unwrap();

        screen_text(&terminal)
    }

    /// 逐行文本（用来定位某一行）。
    fn screen_lines(terminal: &Terminal<TestBackend>) -> Vec<String> {
        screen_text(terminal).lines().map(str::to_string).collect()
    }

    /// 找出包含某段文字的行号。
    fn row_of(terminal: &Terminal<TestBackend>, needle: &str) -> u16 {
        screen_lines(terminal)
            .iter()
            .position(|line| line.contains(needle))
            .unwrap_or_else(|| panic!("画面上找不到「{needle}」")) as u16
    }

    /// 某一行色块的列范围（首列、末列）。宽字符的填充格 diff 不更新，
    /// 但它们只会落在范围内部，首末两列不受影响。
    fn painted_bounds(terminal: &Terminal<TestBackend>, row: u16) -> Option<(u16, u16)> {
        let buffer = terminal.backend().buffer();
        let columns: Vec<u16> = (0..buffer.area.width)
            .filter(|column| background_at(terminal, *column, row).is_some())
            .collect();

        Some((*columns.first()?, *columns.last()?))
    }

    /// 某一格的底色：`Color::Reset` 归一成 `None`（= 跟随终端背景）。
    fn background_at(terminal: &Terminal<TestBackend>, column: u16, row: u16) -> Option<Color> {
        let buffer = terminal.backend().buffer();
        let cell = buffer.cell((column, row)).expect("坐标应当在缓冲区内");

        match cell.bg {
            Color::Reset => None,
            color => Some(color),
        }
    }

    fn app_with_many_blocks(count: usize) -> AppState {
        let mut app = app_with_transcript();

        for index in 0..count {
            app.blocks.push(Block::note(format!("第 {index} 行占位")));
        }

        app
    }

    /// 内容区的文本必须与输入框的文本左对齐 —— 一个没有边框、一个有边框，
    /// 靠无边框面板多补的那一格顶回来。
    #[test]
    fn chat_text_lines_up_with_the_input_text() {
        let mut app = app_with_transcript();

        for ch in "x".chars() {
            app.editor.insert_char(ch);
        }

        let mut terminal = Terminal::new(TestBackend::new(84, 16)).unwrap();
        terminal.draw(|frame| draw(frame, &mut app)).unwrap();

        let lines = screen_lines(&terminal);
        let chat_line = lines
            .iter()
            .find(|line| line.contains("提示"))
            .expect("对话区应当有旁注行");
        let input_row = row_of(&terminal, "输入 ") + 1;
        let input_line = &lines[input_row as usize];

        assert_eq!(
            chat_line.chars().nth(2),
            Some('提'),
            "内容区文本从第 2 列开始：{chat_line}"
        );
        assert_eq!(
            input_line.chars().nth(2),
            Some('x'),
            "输入框文本同样从第 2 列开始（边框 1 + 边距 1）：{input_line}"
        );
    }

    /// 消息色块与输入框色块的左右边缘必须一致 —— 有色块时，视觉对齐的参照是色块边缘，
    /// 而不是缩进后的文字。
    #[test]
    fn message_background_edges_match_the_input_panel() {
        let mut app = app_with_transcript();
        let mut terminal = Terminal::new(TestBackend::new(84, 16)).unwrap();

        terminal.draw(|frame| draw(frame, &mut app)).unwrap();

        let message = painted_bounds(&terminal, row_of(&terminal, "用户消息占位"))
            .expect("用户消息块应当有底色");

        // 对齐参照是"输入框边框以内"那块区域（与输入框自身有没有底色无关）：
        // 取内区再各外扩一格边距
        let inner = app.input_area;
        let input_inner = (
            inner.x - PANEL_PADDING_X,
            inner.x + inner.width + PANEL_PADDING_X - 1,
        );

        assert_eq!(
            message, input_inner,
            "消息色块应对齐输入框边框以内的区域（不是贴到面板边缘）"
        );
    }

    /// 输入的文字必须真的画出来 —— 曾经因为 `Padding` 参数顺序写错，
    /// 输入框内容区被压成 0 高，"输入正常但看不见"。
    #[test]
    fn typed_text_is_visible_in_the_input_panel() {
        let mut app = app_with_transcript();

        for ch in "abc".chars() {
            app.editor.insert_char(ch);
        }

        let screen = render(&mut app, 80, 24);

        assert!(screen.contains("abc"), "输入的文字必须显示出来：\n{screen}");
    }

    #[test]
    fn input_panel_always_has_a_content_line() {
        let mut app = app_with_transcript();
        let mut terminal = Terminal::new(TestBackend::new(80, 24)).unwrap();

        terminal.draw(|frame| draw(frame, &mut app)).unwrap();

        assert!(
            app.input_area.height >= 1,
            "输入框必须留出内容行，否则文字无处渲染：{:?}",
            app.input_area
        );
    }

    #[test]
    fn padding_takes_effect_horizontally_only() {
        let mut app = app_with_transcript();
        let mut terminal = Terminal::new(TestBackend::new(80, 24)).unwrap();

        terminal.draw(|frame| draw(frame, &mut app)).unwrap();

        let first_row = screen_lines(&terminal).first().cloned().unwrap_or_default();

        // 没有顶部内边距：对话区第 0 行就是第一条消息
        assert!(first_row.contains("提示"), "顶部不该多出空行：{first_row}");
    }

    #[test]
    fn both_columns_and_all_three_panels_are_drawn() {
        let mut app = app_with_transcript();
        let screen = render(&mut app, 100, 30);

        assert!(screen.contains("（占位）对话记录区"), "左栏上方是对话内容");
        assert!(screen.contains(" 输入 "), "左栏下方是输入框（带边框标题）");
        assert!(screen.contains(" 信息 "), "右栏是信息栏（带边框标题）");
        assert!(screen.contains("信息栏"), "右栏有信息栏标题");
    }

    /// 右栏渲染的是 reducer 写入的状态，不是写死的占位文案。
    ///
    /// 状态值用 reducer 真会写的短文案：右栏内宽只有 26 列，更长的会被折行、
    /// 在画面里不再是连续字符串（那是 `Wrap` 的正常行为，不是缺陷）。
    #[test]
    fn the_info_panel_shows_the_state_the_reducer_wrote() {
        let mut app = app_with_transcript();
        app.status = "第 3 轮：等待模型…".to_string();

        let screen = render(&mut app, 100, 30);

        assert!(
            screen.contains("第 3 轮：等待模型…"),
            "右栏应当显示 reducer 写的状态：{screen}"
        );
    }

    /// 状态为空时右栏不能是一片空白 —— 否则看不出是"没有状态"还是"渲染坏了"。
    #[test]
    fn an_empty_status_still_says_something() {
        let mut app = app_with_transcript();
        app.status = String::new();

        let screen = render(&mut app, 100, 30);

        assert!(screen.contains("（暂无状态）"), "空状态应当有兜底文案");
    }

    /// 内容区去掉了边框：只剩内容与一格边距（`CHAT_BORDERS = NONE`）。
    #[test]
    fn chat_content_has_no_border_only_padding() {
        let mut app = app_with_transcript();
        let screen = render(&mut app, 96, 24);
        let line = screen
            .lines()
            .find(|line| line.contains("提示"))
            .expect("对话区应当有旁注行");
        let chars: Vec<char> = line.chars().collect();

        assert_eq!(chars[0], ' ', "内容区无边框：用边距顶替边框占位");
        assert_eq!(chars[1], ' ', "无边框面板补到 2 格边距");
        assert_eq!(chars[2], '提', "内容从第 2 列起");
    }

    /// 输入框保留边框，且边框内还有一格边距。
    #[test]
    fn input_panel_keeps_border_and_padding() {
        let mut app = app_with_transcript();
        let screen = render(&mut app, 96, 24);
        let title_row = screen
            .lines()
            .position(|line| line.contains(" 输入 "))
            .expect("输入框应当有标题");
        let content_row = screen
            .lines()
            .nth(title_row + 1)
            .expect("输入框应当有内容行");
        let chars: Vec<char> = content_row.chars().collect();

        assert_eq!(chars[0], '│', "输入框内容行的第一列是边框");
        assert_eq!(chars[1], ' ', "边框内留一格边距");
    }

    #[test]
    fn placeholder_transcript_is_visible() {
        let mut app = app_with_transcript();
        let screen = render(&mut app, 100, 30);

        assert!(screen.contains("用户消息占位"));
        assert!(screen.contains("助手消息占位"));
    }

    #[test]
    fn user_block_is_painted_and_assistant_block_is_not() {
        let mut app = app_with_transcript();
        let mut terminal = Terminal::new(TestBackend::new(96, 24)).unwrap();

        terminal.draw(|frame| draw(frame, &mut app)).unwrap();

        let user_row = row_of(&terminal, "用户消息占位");
        let assistant_row = row_of(&terminal, "助手消息占位");

        // 列 2：无边框内容区补 2 格边距之后的内容起点（与输入框文字对齐）
        assert_eq!(
            background_at(&terminal, 2, user_row),
            USER_BLOCK_BG,
            "用户消息块整行铺底色"
        );
        assert_eq!(
            background_at(&terminal, 2, assistant_row),
            None,
            "助手正文跟随终端背景"
        );
    }

    #[test]
    fn user_block_background_keeps_an_inset_from_the_panel_edge() {
        let mut app = app_with_transcript();
        let mut terminal = Terminal::new(TestBackend::new(96, 24)).unwrap();

        terminal.draw(|frame| draw(frame, &mut app)).unwrap();

        let row = row_of(&terminal, "用户消息占位");
        let buffer = terminal.backend().buffer();
        let painted: Vec<u16> = (0..buffer.area.width)
            .filter(|column| background_at(&terminal, *column, row).is_some())
            .collect();
        let (first, last) = (
            painted.first().copied().expect("应当有底色"),
            painted.last().copied().expect("应当有底色"),
        );

        assert_eq!(
            first, BACKGROUND_INSET_X,
            "色块左右各内缩 {BACKGROUND_INSET_X} 格，与输入框边框以内的区域对齐"
        );
        assert_eq!(
            background_at(&terminal, last + 1, row),
            None,
            "底色在右边距前收住，不糊到右栏"
        );

        // 内容区里每个**可见**格都要有底色。
        // 宽字符后面那格是填充格：终端用宽字符所在格的底色铺满两列，
        // 而 ratatui 的 diff 从不更新填充格（值不可信），所以跳过它们。
        let mut filled = 0u16;

        for column in first..=last {
            if filled > 0 {
                filled -= 1;
                continue;
            }

            let cell = buffer.cell((column, row)).expect("坐标合法");

            assert_eq!(
                cell.bg,
                USER_BLOCK_BG.expect("用例依赖用户块底色已开启"),
                "内容区第 {column} 列（{:?}）漏了底色",
                cell.symbol()
            );

            filled = cell.symbol().width().saturating_sub(1) as u16;
        }
    }

    /// 输入框底色跟随 [`INPUT_BG`] 常量：开着就铺满整块，关着就完全跟随终端背景。
    #[test]
    fn input_panel_background_follows_the_constant() {
        let mut app = app_with_transcript();
        let mut terminal = Terminal::new(TestBackend::new(96, 24)).unwrap();

        terminal.draw(|frame| draw(frame, &mut app)).unwrap();

        let title_row = row_of(&terminal, "输入 ");
        let content_row = title_row + 1;

        // 输入框保留边框，内容从列 2 起（边框 1 列 + 边距 1 列）
        for (label, column, row) in [
            ("边框行", 2, title_row),
            ("边距区", 1, content_row),
            ("内容区", 2, content_row),
        ] {
            assert_eq!(
                background_at(&terminal, column, row),
                INPUT_BG,
                "输入框{label}的底色应当跟随 INPUT_BG"
            );
        }
    }

    #[test]
    fn input_panel_shows_three_content_rows_by_default() {
        let app = app_with_transcript();

        assert_eq!(
            input_height(&app, 80),
            INPUT_MIN_ROWS + INPUT_BORDER_ROWS,
            "空输入框也留出 3 行内容"
        );
    }

    #[test]
    fn input_panel_grows_with_content_but_stays_bounded() {
        let mut app = app_with_transcript();
        let default_height = input_height(&app, 80);

        // 窄宽度（内容区 16 列）下 20 个汉字必然折成 4 行以上，超过默认的 3 行
        for _ in 0..20 {
            app.editor.insert_char('一');
        }

        let grown = input_height(&app, 16);

        assert!(grown > default_height, "内容超过默认行数后输入区应当变高");
        assert!(
            grown <= INPUT_MAX_ROWS + INPUT_BORDER_ROWS,
            "但不能无上限地吞掉对话区"
        );

        let mut app = app_with_transcript();

        for _ in 0..12 {
            app.editor.insert_char('a');
            app.editor.insert_newline();
        }

        assert_eq!(
            input_height(&app, 80),
            INPUT_MAX_ROWS + INPUT_BORDER_ROWS,
            "到上限就不再长"
        );
    }

    #[test]
    fn chat_scroll_follows_bottom_by_default() {
        let mut app = app_with_many_blocks(40);

        render(&mut app, 80, 20);

        assert!(app.follow);
        assert!(app.viewport > 0, "渲染时回填视口高度");
        assert!(app.scroll > 0, "内容超过视口时应该滚到底部");
    }

    #[test]
    fn scrolling_up_stops_following_the_bottom() {
        let mut app = app_with_many_blocks(40);

        render(&mut app, 80, 20);
        app.apply(Action::ScrollUp);
        render(&mut app, 80, 20);

        assert!(!app.follow, "上翻之后不再被拽回底部");
    }

    #[test]
    fn narrow_terminal_does_not_panic() {
        let mut app = app_with_transcript();

        for width in [1u16, 2, 5, 20] {
            let screen = render(&mut app, width, 3);

            assert!(!screen.is_empty());
        }
    }
}
