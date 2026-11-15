//! 界面状态与 reducer：用户意图与对话进展都只改这里，渲染只读。
//!
//! 对话记录**只由事件投影**而来（`UserMessage` / `AssistantMessage`），界面自己不塞消息 ——
//! 这样"屏幕上看到的"和"上下文里记着的"永远一致。

use std::thread::JoinHandle;

use harness_api::agent::{TurnEndReason, TurnId, Usage};
use harness_api::model::Delta;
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
    TurnStarted {
        turn: TurnId,
    },
    UserText {
        text: String,
    },
    AssistantText {
        text: String,
        reasoning: Option<String>,
        usage: Option<Usage>,
    },
    /// 流式增量（正文或推理内容），界面按块落地。
    Delta(Delta),
    ToolStarted {
        turn: TurnId,
        name: String,
        arguments: String,
    },
    ToolFinished {
        turn: TurnId,
        name: String,
        content: String,
        is_error: bool,
    },
    TurnFinished {
        reason: TurnEndReason,
        error: Option<String>,
    },
}

/// 用户意图：键盘 / 鼠标 / 粘贴翻译后的动作。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Action {
    None,
    Quit,
    ClearInput,
    Submit,
    Newline,
    Insert(char),
    Paste(String),
    Backspace,
    Delete,
    MoveLeft,
    MoveRight,
    MoveUp,
    MoveDown,
    LineStart,
    LineEnd,
    ScrollUp,
    ScrollDown,
    PageUp,
    PageDown,
}

/// 对话块的角色：决定前缀与配色。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Role {
    User,
    Assistant,
    /// 思考模式的推理内容：可看，但不是给用户的答复。
    Reasoning,
    /// 工具调用与结果：模型的动作，不是对话正文。
    Tool,
    /// 系统的旁注（提示、失败说明），不是对话的一方。
    Note,
}

/// 界面上单个工具输出保留多少字符：模型看到的是全文，界面只做预览。
const TOOL_PREVIEW_CHARS: usize = 600;

/// 工具输出预览：超长截断并标注总量（正文可能是一整屏文件内容）。
fn tool_preview(text: &str) -> String {
    let total = text.chars().count();

    if total <= TOOL_PREVIEW_CHARS {
        return text.to_string();
    }

    let head: String = text.chars().take(TOOL_PREVIEW_CHARS).collect();

    format!("{head}…（共 {total} 字符，界面只显示前 {TOOL_PREVIEW_CHARS} 字符）")
}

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

    pub fn reasoning(text: impl Into<String>) -> Self {
        Self {
            role: Role::Reasoning,
            text: text.into(),
        }
    }

    pub fn tool(text: impl Into<String>) -> Self {
        Self {
            role: Role::Tool,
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

pub struct App {
    pub blocks: Vec<Block>,
    pub editor: Editor,
    /// 对话区滚动偏移（行）。
    pub scroll: u16,
    /// 是否跟随最新内容：只有"滚到底部"会重新打开它。
    pub follow: bool,
    /// 对话区可视高度（行），渲染时回填。
    pub viewport: u16,
    /// 对话区折行后的总行数，渲染时回填（滚动上限靠它算）。
    pub body_rows: u16,
    /// 输入框内容区（屏幕坐标），渲染时回填：鼠标点击靠它判位置。
    pub input_area: Rect,
    /// 输入内容区的折行宽度，渲染时回填（光标上下移动靠它）。
    pub input_width: u16,
    /// 输入框内部滚动偏移（行）：内容超过框高时，框内首行对应的视觉行号。
    pub input_scroll: u16,
    /// 是否有一轮正在进行：进行中拦下重复提交。
    pub pending: bool,
    /// 正在跑这一轮的后台线程；留着只为发现"线程没了却没发结束事件"。
    pub turn: Option<JoinHandle<()>>,
    /// 正在接收正文增量的块下标（流式落地用；非流式时为 `None`）。
    live_assistant: Option<usize>,
    /// 正在接收推理增量的块下标。
    live_reasoning: Option<usize>,
    pub status: String,
    pub quit: bool,
}

impl App {
    pub fn new(model: String, live: bool) -> Self {
        let suffix = if live {
            String::new()
        } else {
            "（未配置模型，提交会报缺后端）".to_string()
        };

        Self {
            blocks: Vec::new(),
            editor: Editor::new(),
            scroll: 0,
            follow: true,
            viewport: 0,
            body_rows: 0,
            input_area: Rect::ZERO,
            input_width: u16::MAX,
            input_scroll: 0,
            pending: false,
            turn: None,
            live_assistant: None,
            live_reasoning: None,
            status: format!("就绪{suffix}：{model}"),
            quit: false,
        }
    }

    /// 应用一个用户动作；需要外部执行的意图以 [`Effect`] 返回。
    pub fn apply(&mut self, action: Action) -> Option<Effect> {
        let width = usize::from(self.input_width);

        match action {
            Action::None => {}
            Action::Quit => self.quit = true,
            Action::ClearInput => self.editor.clear(),
            Action::Submit => return self.submit(),
            Action::Newline => self.editor.newline(),
            Action::Insert(ch) => self.editor.insert_char(ch),
            Action::Paste(text) => self.editor.insert_str(&text.replace("\r\n", "\n")),
            Action::Backspace => self.editor.backspace(),
            Action::Delete => self.editor.delete(),
            Action::MoveLeft => self.editor.move_left(),
            Action::MoveRight => self.editor.move_right(),
            Action::MoveUp => self.editor.move_up(width),
            Action::MoveDown => self.editor.move_down(width),
            Action::LineStart => self.editor.move_line_start(width),
            Action::LineEnd => self.editor.move_line_end(width),
            Action::ScrollUp => self.scroll_by(-1),
            Action::ScrollDown => self.scroll_by(1),
            Action::PageUp => self.scroll_by(-(self.page() as isize)),
            Action::PageDown => self.scroll_by(self.page() as isize),
        }

        None
    }

    /// 应用一条来自对话线程的进展。
    pub fn apply_ui(&mut self, event: UiEvent) {
        match event {
            UiEvent::TurnStarted { turn } => self.status = format!("第 {turn} 轮：等待模型…"),
            UiEvent::UserText { text } => self.push(Block::user(text)),
            UiEvent::Delta(delta) => self.stream_delta(delta),
            UiEvent::AssistantText {
                text,
                reasoning,
                usage,
            } => {
                // 流式时已经有活的块：用最终消息定稿（以服务端的完整正文为准）；
                // 最终正文为空就把空块撤掉，不留一行光秃秃的前缀
                match self.live_assistant.take() {
                    Some(index) if text.trim().is_empty() => {
                        if index + 1 == self.blocks.len() {
                            self.blocks.pop();
                        } else {
                            self.blocks[index].text.clear();
                        }
                    }
                    Some(index) => self.blocks[index].text = text,
                    None if !text.trim().is_empty() => self.push(Block::assistant(text)),
                    None => {}
                }

                if let Some(index) = self.live_reasoning.take()
                    && let Some(reasoning) = reasoning
                {
                    self.blocks[index].text = reasoning;
                }

                if let Some(usage) = usage {
                    self.status = format!(
                        "上一轮用量：prompt {} / completion {} / total {}",
                        usage.prompt_tokens, usage.completion_tokens, usage.total_tokens
                    );
                }
            }
            UiEvent::ToolStarted {
                turn,
                name,
                arguments,
            } => {
                self.status = format!("第 {turn} 轮：执行工具 {name}…");
                self.push(Block::tool(format!("调用 {name} {arguments}")));
            }
            UiEvent::ToolFinished {
                turn,
                name,
                content,
                is_error,
            } => {
                let verdict = if is_error { "失败" } else { "完成" };
                self.status = format!("第 {turn} 轮：工具 {name} {verdict}，等待模型…");
                self.push(Block::tool(format!(
                    "{name} 结果：{}",
                    tool_preview(&content)
                )));
            }
            UiEvent::TurnFinished { reason, error } => {
                self.live_assistant = None;
                self.live_reasoning = None;
                self.pending = false;
                self.turn = None;
                self.status = format!("空闲（上一轮：{}）", reason.as_str());

                if let Some(error) = error {
                    // 拦截 / 取消不是"失败"：分开措辞，免得把门禁当成故障排查
                    let label = match reason {
                        TurnEndReason::Blocked => "本轮被拦截",
                        TurnEndReason::Aborted => "本轮已取消",
                        _ => "本轮失败",
                    };

                    self.push(Block::note(format!("{label}：{error}")));
                }
            }
        }
    }

    /// 把一段流式增量接到对应的活块上；没有活块就新建一个。
    fn stream_delta(&mut self, delta: Delta) {
        match delta {
            Delta::Text(text) => self.append_streaming(false, text),
            Delta::Reasoning(text) => self.append_streaming(true, text),
        }
    }

    fn append_streaming(&mut self, reasoning: bool, text: String) {
        if text.is_empty() {
            return;
        }

        let slot = if reasoning {
            self.live_reasoning
        } else {
            self.live_assistant
        };

        if let Some(index) = slot {
            self.blocks[index].text.push_str(&text);
            return;
        }

        let block = if reasoning {
            Block::reasoning("")
        } else {
            Block::assistant("")
        };

        self.blocks.push(block);
        let index = self.blocks.len() - 1;

        if reasoning {
            self.live_reasoning = Some(index);
        } else {
            self.live_assistant = Some(index);
        }

        self.blocks[index].text.push_str(&text);
    }

    /// 后台线程已经结束、这一轮却没收到结束事件 —— 线程是被 panic 带走的。
    ///
    /// 不处理的话界面会永久停在"等待模型…"，Enter 从此无效。
    pub fn turn_vanished(&mut self) -> bool {
        if !self.pending {
            return false;
        }

        let Some(handle) = &self.turn else {
            return false;
        };

        if !handle.is_finished() {
            return false;
        }

        self.pending = false;
        self.turn = None;
        self.status = "空闲（上一轮：对话线程意外结束）".to_string();
        self.push(Block::note(
            "本轮失败：对话线程意外结束（模型实现里可能有 panic）",
        ));

        true
    }

    /// 鼠标点击：落在输入框里就把光标移到点击处，点别处不动。
    pub fn click(&mut self, column: u16, row: u16) {
        let area = self.input_area;

        if !area.contains(Position::new(column, row)) {
            return;
        }

        let line = usize::from(self.input_scroll) + usize::from(row - area.y);
        let offset = column.saturating_sub(area.x);

        self.editor
            .place_cursor_at(line, offset, usize::from(self.input_width));
    }

    /// 滚动对话区：上滚即脱离跟随；下滚到底则重新跟随。
    fn scroll_by(&mut self, delta: isize) {
        let limit = self.max_scroll();

        if delta < 0 {
            self.follow = false;
            self.scroll = self.scroll.saturating_sub(delta.unsigned_abs() as u16);
            return;
        }

        let next = self.scroll.saturating_add(delta as u16);

        if next >= limit {
            self.scroll = limit;
            self.follow = true;
            return;
        }

        self.scroll = next;
        self.follow = false;
    }

    fn max_scroll(&self) -> u16 {
        self.body_rows.saturating_sub(self.viewport)
    }

    /// 一页的行数：视口高度减一，留一行重叠。
    fn page(&self) -> u16 {
        self.viewport.saturating_sub(1).max(1)
    }

    fn push(&mut self, block: Block) {
        self.blocks.push(block);
    }

    /// 提交输入：一轮还在跑时直接丢弃（编辑器内容保留），避免并发跑两轮。
    fn submit(&mut self) -> Option<Effect> {
        if self.editor.is_empty() || self.pending {
            return None;
        }

        let text = self.editor.take();
        self.pending = true;
        self.follow = true;
        self.live_assistant = None;
        self.live_reasoning = None;

        Some(Effect::Submit(text))
    }
}
