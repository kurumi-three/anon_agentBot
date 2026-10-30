//! 界面状态与 reducer：`Action` → `AppState`，渲染只读它。
//!
//! 状态与渲染分离是刻意的（设计见仓库 `docs/harness-agent-loop.md` 6.2）：
//! reducer 与渲染都是纯函数，可以脱开终端单测。
//!
//! 输入有两路，汇进同一个 reducer：
//! - [`Action`]：键盘 / 鼠标 / 粘贴翻译后的用户意图；
//! - [`UiEvent`]：对话线程经事件总线回来的进展（用户消息、助手回复、轮结束）。
//!
//! reducer 自身不做 I/O：需要外部执行的意图以 [`Effect`] 交还给界面循环。

use harness_api::agent::{TurnEndReason, TurnId, Usage};
use ratatui::layout::{Position, Rect};

use super::editor::Editor;

/// reducer 需要外部执行的效果（界面循环负责落地）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Effect {
    /// 把一条用户输入交给对话线程。
    Submit(String),
}

/// 对话线程回流的进展。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum UiEvent {
    /// 一轮开始：界面进入"思考中"。
    TurnStarted { turn: TurnId },
    /// 用户消息：界面据此追加用户块。
    UserText { text: String },
    /// 助手回复。
    AssistantText { text: String, usage: Option<Usage> },
    /// 一轮结束：退出"思考中"；失败时带原因。
    TurnFinished {
        reason: TurnEndReason,
        error: Option<String>,
    },
}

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
/// 当前只有"角色 + 文本"；将来接工具时在这里扩展工具块与 reasoning 块，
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
    /// 对话记录：只由对话事件投影而来（界面自己不往里塞消息）。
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
    /// 是否有一轮正在进行：进行中拦下重复提交。
    pub pending: bool,
    /// 正在跑这一轮的后台线程。
    ///
    /// 留着它只为了一件事：判断线程是不是**已经没了却没发出结束事件**
    /// （模型实现里 panic）。不留句柄的话，界面会永远停在"等待模型…"并静默拒收一切提交。
    pub turn_thread: Option<std::thread::JoinHandle<()>>,
    /// 信息栏文本（当前接的模型、上一轮结果等）。
    pub status: String,
    /// 是否退出事件循环。
    pub should_quit: bool,
}

impl AppState {
    pub fn new() -> Self {
        Self {
            blocks: Vec::new(),
            editor: Editor::new(),
            scroll: 0,
            follow: true,
            viewport: 0,
            input_area: Rect::ZERO,
            input_scroll: 0,
            pending: false,
            turn_thread: None,
            status: String::new(),
            should_quit: false,
        }
    }

    /// 应用一个用户动作；需要外部执行的意图以 [`Effect`] 返回。
    pub fn apply(&mut self, action: Action) -> Option<Effect> {
        match action {
            Action::None => {}
            Action::Quit => self.should_quit = true,
            Action::ClearInput => self.editor.clear(),
            Action::Submit => return self.submit(),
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

        None
    }

    /// 应用一条来自对话线程的进展。
    pub fn apply_ui_event(&mut self, event: UiEvent) {
        match event {
            UiEvent::TurnStarted { turn } => self.status = format!("第 {turn} 轮：等待模型…"),
            UiEvent::UserText { text } => self.push(Block::user(text)),
            UiEvent::AssistantText { text, usage } => {
                self.push(Block::assistant(text));

                if let Some(usage) = usage {
                    self.status = format!(
                        "上一轮用量：prompt {} / completion {} / total {}",
                        usage.prompt_tokens, usage.completion_tokens, usage.total_tokens
                    );
                }
            }
            UiEvent::TurnFinished { reason, error } => {
                self.pending = false;
                self.turn_thread = None;
                self.status = format!("空闲（上一轮：{}）", reason.as_str());

                if let Some(error) = error {
                    self.push(Block::note(format!("本轮失败：{error}")));
                }
            }
        }
    }

    /// 后台线程已经结束、这一轮却没收到结束事件 —— 线程是被 panic 带走的。
    ///
    /// 把它变成一次**可见的失败**并放行后续提交；返回是否真的处理了。
    /// 不做这件事的后果不是少一条日志，而是界面永久卡在"等待模型…"、Enter 从此无效。
    pub fn turn_thread_vanished(&mut self) -> bool {
        if !self.pending {
            return false;
        }

        let Some(handle) = &self.turn_thread else {
            return false;
        };

        if !handle.is_finished() {
            return false;
        }

        self.pending = false;
        self.turn_thread = None;
        self.status = "空闲（上一轮：对话线程意外结束）".to_string();
        self.push(Block::note(
            "本轮失败：对话线程意外结束（模型实现里可能有 panic）",
        ));

        true
    }

    /// 追加一块内容并恢复跟随。
    fn push(&mut self, block: Block) {
        self.blocks.push(block);
        self.follow = true;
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

    /// 提交输入：把文本作为一次投递交给界面循环。
    ///
    /// 这里**不写对话记录** —— 用户块同样由事件驱动（`UserMessage` 事件回来时才追加），
    /// 保证"界面上出现的内容都来自事件"这条纪律不被绕过。
    /// 一轮还在跑时直接丢弃本次提交（编辑器内容保留），避免并发跑两轮。
    fn submit(&mut self) -> Option<Effect> {
        if self.editor.is_empty() || self.pending {
            return None;
        }

        let text = self.editor.take();
        self.pending = true;
        self.follow = true;

        Some(Effect::Submit(text))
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
}

impl Default for AppState {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn block_count(state: &AppState) -> usize {
        state.blocks.len()
    }

    #[test]
    fn submitting_hands_the_text_over_instead_of_writing_it() {
        let mut state = AppState::new();

        for ch in "你好".chars() {
            state.apply(Action::Insert(ch));
        }

        let effect = state.apply(Action::Submit);

        assert_eq!(effect, Some(Effect::Submit("你好".to_string())));
        assert!(state.editor.is_empty(), "提交后输入区必须清空");
        assert_eq!(
            block_count(&state),
            0,
            "提交本身不写对话记录：等事件回来才追加"
        );
        assert!(state.pending, "提交后进入等待状态");
    }

    #[test]
    fn submitting_empty_input_does_nothing() {
        let mut state = AppState::new();
        let before = block_count(&state);

        state.apply(Action::Submit);

        assert_eq!(block_count(&state), before);
    }

    /// 后台线程被模型里的 panic 带走时，界面必须**放行并解释**，
    /// 而不是永远停在"等待模型…"、Enter 从此无效。
    #[test]
    fn a_vanished_turn_thread_is_surfaced_instead_of_hanging() {
        let mut state = AppState::new();
        state.pending = true;
        state.turn_thread = Some(std::thread::spawn(|| {}));

        while state
            .turn_thread
            .as_ref()
            .is_some_and(|handle| !handle.is_finished())
        {
            std::thread::yield_now();
        }

        assert!(
            state.turn_thread_vanished(),
            "线程已结束却没结束事件，算异常"
        );
        assert!(!state.pending, "应当放行后续提交");
        assert!(state.status.contains("意外结束"), "{}", state.status);
        assert!(
            state
                .blocks
                .iter()
                .any(|block| block.role == Role::Note && block.text.contains("意外结束")),
            "应当在对话记录里留下可读原因"
        );
    }

    #[test]
    fn a_running_turn_thread_is_left_alone() {
        let mut state = AppState::new();
        let (release, wait) = std::sync::mpsc::channel::<()>();

        state.pending = true;
        state.turn_thread = Some(std::thread::spawn(move || {
            let _ = wait.recv();
        }));

        assert!(!state.turn_thread_vanished(), "线程还在跑就不该动它");
        assert!(state.pending);

        drop(release); // 放它结束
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
