//! 界面状态与 reducer：`Action` → `AppState`，渲染只读它。
//!
//! 状态与渲染分离是刻意的（设计见仓库 `docs/harness-agent-loop.md` 6.2）：
//! reducer 与渲染都是纯函数，可以脱开终端单测；将来接 agent 时，只是多一路
//! 事件来源（事件日志 → 同一个 reducer），不需要第二套渲染代码。

use ratatui::layout::{Position, Rect};

use super::editor::Editor;

/// 用户意图：键盘 / 鼠标 / 粘贴翻译后的动作，reducer 的唯一输入。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Action {
    /// 没有对应行为（例如未绑定的组合键）。
    None,
    /// 退出界面。
    Quit,
    /// 清空输入。
    ClearInput,
    /// 提交输入。
    Submit,
    /// 输入区换行。
    Newline,
    Insert(char),
    /// 粘贴整段文本（bracketed paste 一次到达）。
    Paste(String),
    Backspace,
    Delete,
    MoveLeft,
    MoveRight,
    MoveUp,
    MoveDown,
    LineStart,
    LineEnd,
    /// 对话区上滚一行。
    ScrollUp,
    /// 对话区下滚一行。
    ScrollDown,
    /// 对话区上翻一页。
    PageUp,
    /// 对话区下翻一页。
    PageDown,
    /// 回到对话底部并恢复跟随。
    ScrollToBottom,
}

/// 对话块的角色：决定前缀与配色。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Role {
    User,
    Assistant,
    /// 系统的旁注（占位说明、提示等），不是对话的一方。
    Note,
}

/// 对话记录里的一块内容。
///
/// 当前只有"角色 + 文本"；将来接 agent 时在这里扩展工具块与 reasoning 块，
/// 渲染侧按角色/类型分支即可。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Block {
    pub role: Role,
    pub text: String,
}

impl Block {
    pub fn user(text: impl Into<String>) -> Self {
        Self {
            role: Role::User,
            text: text.into(),
        }
    }

    pub fn assistant(text: impl Into<String>) -> Self {
        Self {
            role: Role::Assistant,
            text: text.into(),
        }
    }

    pub fn note(text: impl Into<String>) -> Self {
        Self {
            role: Role::Note,
            text: text.into(),
        }
    }
}

pub struct AppState {
    /// 对话记录（当前是占位内容，将来由事件日志投影而来）。
    pub blocks: Vec<Block>,
    /// 输入编辑器。
    pub editor: Editor,
    /// 对话区滚动偏移（行）。
    pub scroll: u16,
    /// 是否跟随最新内容：用户上翻即解除，回到底部自动恢复。
    pub follow: bool,
    /// 对话区可视高度（行），渲染时回填，供翻页计算。
    pub viewport: u16,
    /// 输入框内容区（屏幕坐标），渲染时回填：鼠标点击要靠它判断"点到没点到输入框"。
    pub input_area: Rect,
    /// 输入框内部滚动偏移（行）：输入内容超过框高时，框内首行对应的视觉行号。
    pub input_scroll: u16,
    /// 是否退出事件循环。
    pub should_quit: bool,
}

impl AppState {
    pub fn new() -> Self {
        Self {
            blocks: AppState::placeholder_blocks(),
            editor: Editor::new(),
            scroll: 0,
            follow: true,
            viewport: 0,
            input_area: Rect::ZERO,
            input_scroll: 0,
            should_quit: false,
        }
    }

    /// 应用一个动作。
    pub fn apply(&mut self, action: Action) {
        match action {
            Action::None => {}
            Action::Quit => self.should_quit = true,
            Action::ClearInput => self.editor.clear(),
            Action::Submit => self.submit(),
            Action::Newline => self.editor.insert_newline(),
            Action::Insert(ch) => self.editor.insert_char(ch),
            Action::Paste(text) => self.paste(&text),
            Action::Backspace => self.editor.backspace(),
            Action::Delete => self.editor.delete(),
            Action::MoveLeft => self.editor.move_left(),
            Action::MoveRight => self.editor.move_right(),
            Action::MoveUp => self.editor.move_up(),
            Action::MoveDown => self.editor.move_down(),
            Action::LineStart => self.editor.move_line_start(),
            Action::LineEnd => self.editor.move_line_end(),
            Action::ScrollUp => self.scroll_by(-1),
            Action::ScrollDown => self.scroll_by(1),
            Action::PageUp => self.scroll_by(-(self.page() as isize)),
            Action::PageDown => self.scroll_by(self.page() as isize),
            Action::ScrollToBottom => self.follow = true,
        }
    }

    /// 鼠标点击：落在输入框里就把光标移到点击处，点别处不动。
    ///
    /// 全屏只有一个可输入区域，所以"点击聚焦"实际等价于"点击定位光标" ——
    /// 比单纯聚焦有用，也不需要引入焦点概念。
    pub fn click(&mut self, column: u16, row: u16) {
        if !self.input_area.contains(Position::new(column, row)) {
            return;
        }

        let visual_row = self.input_scroll as usize + (row - self.input_area.y) as usize;
        let offset = column.saturating_sub(self.input_area.x);

        self.editor
            .place_cursor_at(visual_row, offset, self.input_area.width as usize);
    }

    /// 粘贴：换行统一成 `\n`（终端可能送 `\r\n`），再整段插入光标处。
    fn paste(&mut self, text: &str) {
        let normalized = text.replace("\r\n", "\n").replace('\r', "\n");

        self.editor.insert_str(&normalized);
    }

    /// 提交输入。
    ///
    /// **当前是占位行为**：对话层尚未接线，所以输入不写入对话记录，只回一条占位响应。
    /// 接线后这里改为投递 `followup` / `steer`（见 `docs/harness-agent-loop.md` 6.4）。
    fn submit(&mut self) {
        if self.editor.is_empty() {
            return;
        }

        let text = self.editor.take();

        self.blocks.push(Block::note(format!(
            "（占位响应）对话层尚未接线：本次 {count} 个字符未投递，等 agent 接线后改为发送给模型。",
            count = text.chars().count()
        )));
        self.follow = true;
    }

    /// 滚动对话区：一旦用户主动滚动就解除跟随。
    fn scroll_by(&mut self, delta: isize) {
        self.follow = false;

        let next = self.scroll as isize + delta;
        self.scroll = next.clamp(0, u16::MAX as isize) as u16;
    }

    /// 一页的行数：视口高度减一，留一行重叠避免"断头"。
    fn page(&self) -> u16 {
        self.viewport.saturating_sub(1).max(1)
    }

    /// 骨架阶段的占位内容：标注清楚是占位，避免被误读成真实消息。
    fn placeholder_blocks() -> Vec<Block> {
        vec![
            Block::note("（占位）对话记录区：agent 接线后由事件日志投影渲染。"),
            Block::user("用户消息占位：用于检查左栏排版与滚动"),
            Block::assistant("助手消息占位：这里是助手正文的展示位置"),
        ]
    }
}

impl Default for AppState {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn placeholder_count(state: &AppState) -> usize {
        state.blocks.len()
    }

    #[test]
    fn typing_then_submitting_keeps_input_out_of_transcript() {
        let mut state = AppState::new();
        let before = placeholder_count(&state);

        for ch in "你好".chars() {
            state.apply(Action::Insert(ch));
        }

        state.apply(Action::Submit);

        assert!(state.editor.is_empty(), "提交后输入区必须清空");
        assert_eq!(placeholder_count(&state), before + 1, "只追加占位响应");

        let last = state.blocks.last().unwrap();

        assert_eq!(last.role, Role::Note);
        assert!(last.text.contains("2 个字符"), "占位响应回报提交规模");

        for block in &state.blocks {
            assert!(!block.text.contains("你好"), "输入内容不写入对话记录");
        }
    }

    #[test]
    fn submitting_empty_input_does_nothing() {
        let mut state = AppState::new();
        let before = placeholder_count(&state);

        state.apply(Action::Submit);

        assert_eq!(placeholder_count(&state), before);
    }

    #[test]
    fn scrolling_detaches_following_and_bottom_restores_it() {
        let mut state = AppState::new();
        state.viewport = 10;

        assert!(state.follow, "默认跟随最新内容");

        state.apply(Action::ScrollUp);

        assert!(!state.follow, "用户上翻即解除跟随");
        assert_eq!(state.scroll, 0, "已经在顶部，不能再上滚");

        state.apply(Action::ScrollDown);
        state.apply(Action::ScrollToBottom);

        assert!(state.follow, "回到底部恢复跟随");
    }

    #[test]
    fn page_size_never_reaches_zero() {
        let mut state = AppState::new();

        // 视口还没回填时（0），翻页也必须能推进
        state.apply(Action::ScrollDown);
        state.apply(Action::PageDown);

        assert!(state.scroll > 0);
    }

    #[test]
    fn quit_and_clear_are_wired() {
        let mut state = AppState::new();

        state.apply(Action::Insert('a'));
        state.apply(Action::ClearInput);

        assert!(state.editor.is_empty());
        assert!(!state.should_quit);

        state.apply(Action::Quit);

        assert!(state.should_quit);
    }
}
