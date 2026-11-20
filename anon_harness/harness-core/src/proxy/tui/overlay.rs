//! 叠层（弹窗）：命令面板、模型 / 后端选择、模型参数、工具授权。
//!
//! 叠层只做两件事：**自己的状态**与**一个动作怎么改状态**。渲染在 [`super::view`]，
//! 按键路由在 [`super::app::App`] —— 栈顶接收输入，下面的叠层只负责显示。
//!
//! 没有窗口系统：每个叠层是一个 `Frame` 上的居中矩形，渲染顺序决定谁在上面。

use std::sync::mpsc::Sender;

use unicode_width::UnicodeWidthChar;

use harness_api::event::agent::{Answer, QuestionOption};
use harness_api::model::ModelOptions;

use super::app::Action;
use super::editor::Editor;

/// 用户对一次工具调用的决定。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Decision {
    /// 只允许这一次。
    Allow,
    /// 本次会话内不再询问同类工具。
    AllowAlways,
    /// 拒绝：原因作为失败结果回到模型。
    Deny,
}

/// 命令面板里的命令。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CommandId {
    /// 打开模型 / 后端选择。
    Model,
    /// 打开模型参数（推理档位 / 输出上限）。
    Params,
    /// 清空输入框。
    ClearInput,
    /// 对话区回到底部并恢复跟随。
    Bottom,
    /// 退出 TUI。
    Quit,
}

/// 一条命令：标题给人看，描述在选中时显示在脚注里。
pub struct Command {
    pub id: CommandId,
    pub title: &'static str,
    pub description: &'static str,
}

/// 命令清单。加一条命令 = 在这里加一行 + 在 [`CommandId`] 加一个变体。
pub const COMMANDS: &[Command] = &[
    Command {
        id: CommandId::Model,
        title: "切换模型 / 后端",
        description: "列出已注册的提供商，装载选中的后端并切换当前生成模型",
    },
    Command {
        id: CommandId::Params,
        title: "模型参数",
        description: "列出当前后端可调的参数（推理档位 / 输出上限），改完立即生效",
    },
    Command {
        id: CommandId::ClearInput,
        title: "清空输入",
        description: "只清输入框，不影响对话记录与上下文",
    },
    Command {
        id: CommandId::Bottom,
        title: "回到底部",
        description: "对话区滚到最新内容并恢复跟随",
    },
    Command {
        id: CommandId::Quit,
        title: "退出",
        description: "结束当前会话并退出 TUI",
    },
];

/// 单行过滤输入：按 `char` 存，光标是字符下标（CJK 光标列按显示宽度算）。
#[derive(Debug, Default, Clone)]
pub struct Filter {
    chars: Vec<char>,
    cursor: usize,
}

impl Filter {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn text(&self) -> String {
        self.chars.iter().collect()
    }

    pub fn is_empty(&self) -> bool {
        self.chars.is_empty()
    }

    /// 光标前的显示宽度（列）。
    pub fn cursor_width(&self) -> u16 {
        self.chars[..self.cursor]
            .iter()
            .map(|ch| ch.width().unwrap_or(0))
            .sum::<usize>() as u16
    }

    pub fn insert(&mut self, ch: char) {
        self.chars.insert(self.cursor, ch);
        self.cursor += 1;
    }

    pub fn insert_str(&mut self, text: &str) {
        // 过滤框是单行的：粘贴里的换行折成空格，而不是塞进匹配串
        for ch in text.chars() {
            self.insert(match ch {
                '\n' | '\r' | '\t' => ' ',
                other => other,
            });
        }
    }

    pub fn backspace(&mut self) {
        if self.cursor == 0 {
            return;
        }

        self.cursor -= 1;
        self.chars.remove(self.cursor);
    }

    pub fn delete(&mut self) {
        if self.cursor < self.chars.len() {
            self.chars.remove(self.cursor);
        }
    }

    pub fn left(&mut self) {
        self.cursor = self.cursor.saturating_sub(1);
    }

    pub fn right(&mut self) {
        self.cursor = (self.cursor + 1).min(self.chars.len());
    }

    pub fn home(&mut self) {
        self.cursor = 0;
    }

    pub fn end(&mut self) {
        self.cursor = self.chars.len();
    }
}

/// 过滤匹配：不区分大小写的子串；空过滤匹配全部。
fn matches(text: &str, filter: &str) -> bool {
    filter.is_empty() || text.to_lowercase().contains(&filter.to_lowercase())
}

/// 一个叠层该产生的结果。
pub enum OverlayOutcome {
    /// 什么都不做。
    None,
    /// 关掉栈顶。
    Close,
    /// 命令面板选中了一条命令。
    Command(CommandId),
    /// 模型 / 后端选择里选中了一个 `kind`。
    SwitchBackend(String),
    /// 参数面板改了一组值，等宿主应用。
    Configure(ModelOptions),
    /// 工具授权有了决定。
    Approval(Decision),
    /// 提问有了答案（空答案 = 用户跳过）。
    Answer(Answer),
}

/// 命令面板：过滤 + 选中。
pub struct Palette {
    pub filter: Filter,
    pub selected: usize,
}

impl Palette {
    pub fn new() -> Self {
        Self {
            filter: Filter::new(),
            selected: 0,
        }
    }

    /// 当前过滤条件下的命令（顺序固定）。
    pub fn items(&self) -> Vec<&'static Command> {
        let filter = self.filter.text();

        COMMANDS
            .iter()
            .filter(|command| {
                matches(command.title, &filter) || matches(command.description, &filter)
            })
            .collect()
    }

    pub fn handle(&mut self, action: Action) -> OverlayOutcome {
        match action {
            Action::Cancel | Action::Palette => OverlayOutcome::Close,

            Action::MoveUp | Action::Prev | Action::ScrollUp => {
                self.select_previous();
                OverlayOutcome::None
            }
            Action::MoveDown | Action::Next | Action::ScrollDown => {
                self.select_next();
                OverlayOutcome::None
            }

            Action::Submit => self
                .items()
                .get(self.selected)
                .map(|command| OverlayOutcome::Command(command.id))
                .unwrap_or(OverlayOutcome::None),

            Action::Insert(ch) => {
                self.filter.insert(ch);
                self.selected = 0;
                OverlayOutcome::None
            }
            Action::Paste(text) => {
                self.filter.insert_str(&text);
                self.selected = 0;
                OverlayOutcome::None
            }
            Action::Backspace => {
                self.filter.backspace();
                self.selected = 0;
                OverlayOutcome::None
            }
            Action::Delete => {
                self.filter.delete();
                self.selected = 0;
                OverlayOutcome::None
            }
            Action::MoveLeft => {
                self.filter.left();
                OverlayOutcome::None
            }
            Action::MoveRight => {
                self.filter.right();
                OverlayOutcome::None
            }
            Action::LineStart => {
                self.filter.home();
                OverlayOutcome::None
            }
            Action::LineEnd => {
                self.filter.end();
                OverlayOutcome::None
            }

            _ => OverlayOutcome::None,
        }
    }

    fn select_previous(&mut self) {
        let len = self.items().len();

        if len == 0 {
            self.selected = 0;
            return;
        }

        self.selected = if self.selected == 0 {
            len - 1
        } else {
            self.selected - 1
        };
    }

    fn select_next(&mut self) {
        let len = self.items().len();

        if len == 0 {
            self.selected = 0;
            return;
        }

        self.selected = (self.selected + 1) % len;
    }
}

/// 模型 / 后端选择：列出提供商注册表里的 `kind`。
pub struct Picker {
    pub filter: Filter,
    pub selected: usize,
    /// 打开时的提供商清单（注册表快照；顺序已排序）。
    pub kinds: Vec<String>,
}

impl Picker {
    pub fn new(kinds: Vec<String>) -> Self {
        Self {
            filter: Filter::new(),
            selected: 0,
            kinds,
        }
    }

    /// 当前过滤条件下的 `kind`。
    pub fn items(&self) -> Vec<&str> {
        let filter = self.filter.text();

        self.kinds
            .iter()
            .map(String::as_str)
            .filter(|kind| matches(kind, &filter))
            .collect()
    }

    pub fn handle(&mut self, action: Action) -> OverlayOutcome {
        match action {
            Action::Cancel | Action::Palette => OverlayOutcome::Close,

            Action::MoveUp | Action::Prev | Action::ScrollUp => {
                self.select_previous();
                OverlayOutcome::None
            }
            Action::MoveDown | Action::Next | Action::ScrollDown => {
                self.select_next();
                OverlayOutcome::None
            }

            Action::Submit => self
                .items()
                .get(self.selected)
                .map(|kind| OverlayOutcome::SwitchBackend((*kind).to_string()))
                .unwrap_or(OverlayOutcome::None),

            Action::Insert(ch) => {
                self.filter.insert(ch);
                self.selected = 0;
                OverlayOutcome::None
            }
            Action::Paste(text) => {
                self.filter.insert_str(&text);
                self.selected = 0;
                OverlayOutcome::None
            }
            Action::Backspace => {
                self.filter.backspace();
                self.selected = 0;
                OverlayOutcome::None
            }
            Action::Delete => {
                self.filter.delete();
                self.selected = 0;
                OverlayOutcome::None
            }
            Action::MoveLeft => {
                self.filter.left();
                OverlayOutcome::None
            }
            Action::MoveRight => {
                self.filter.right();
                OverlayOutcome::None
            }
            Action::LineStart => {
                self.filter.home();
                OverlayOutcome::None
            }
            Action::LineEnd => {
                self.filter.end();
                OverlayOutcome::None
            }

            _ => OverlayOutcome::None,
        }
    }

    fn select_previous(&mut self) {
        let len = self.items().len();

        if len == 0 {
            self.selected = 0;
            return;
        }

        self.selected = if self.selected == 0 {
            len - 1
        } else {
            self.selected - 1
        };
    }

    fn select_next(&mut self) {
        let len = self.items().len();

        if len == 0 {
            self.selected = 0;
            return;
        }

        self.selected = (self.selected + 1) % len;
    }
}

/// 工具授权：模型请求执行有副作用的工具，等待用户决定。
pub struct Approval {
    /// 工具名（模型可见名）。
    pub tool: String,
    /// 模型给的原始 JSON 参数。
    pub arguments: String,
    /// 0 = 允许一次 / 1 = 总是允许 / 2 = 拒绝。
    pub selected: usize,
    /// 把决定送回被阻塞的对话线程。
    pub reply: Sender<Decision>,
}

impl Approval {
    pub fn new(tool: String, arguments: String, reply: Sender<Decision>) -> Self {
        Self {
            tool,
            arguments,
            selected: 0,
            reply,
        }
    }

    pub fn handle(&mut self, action: Action) -> OverlayOutcome {
        match action {
            Action::Cancel => OverlayOutcome::Approval(Decision::Deny),
            Action::Submit => OverlayOutcome::Approval(match self.selected {
                0 => Decision::Allow,
                1 => Decision::AllowAlways,
                _ => Decision::Deny,
            }),

            Action::MoveUp | Action::Prev | Action::ScrollUp => {
                self.selected = self.selected.saturating_sub(1);
                OverlayOutcome::None
            }
            Action::MoveDown | Action::Next | Action::ScrollDown => {
                self.selected = (self.selected + 1).min(2);
                OverlayOutcome::None
            }

            Action::Insert('y') => OverlayOutcome::Approval(Decision::Allow),
            Action::Insert('a') => OverlayOutcome::Approval(Decision::AllowAlways),
            Action::Insert('n') => OverlayOutcome::Approval(Decision::Deny),

            _ => OverlayOutcome::None,
        }
    }
}

/// 提问：模型通过工具向用户要一个答案，用户作答后对话线程继续。
///
/// 两种模式：**候选模式**（↑↓ + 数字 + 多选，末尾固定一行「其他…」）与
/// **自由输入模式**（复用 [`Editor`]）。没有候选时直接进自由输入。
pub struct Question {
    /// 发问方（工具名）。
    pub source: &'static str,
    /// 短标题；空串表示不显示。
    pub header: String,
    /// 问题正文。
    pub text: String,
    /// 候选答案。
    pub options: Vec<QuestionOption>,
    /// 是否多选。
    pub multi: bool,
    /// 选中行；`options.len()` 是「其他…」那一行。
    pub selected: usize,
    /// 多选勾选位（与 `options` 等长）。
    pub marked: Vec<bool>,
    /// 是否在自由输入模式。
    pub free: bool,
    /// 自由输入的编辑缓冲。
    pub editor: Editor,
    /// 正文折行宽度：渲染时回填，光标移动与折行共用。
    pub width: u16,
    /// 把答案送回被阻塞的对话线程。
    pub reply: Sender<Answer>,
}

impl Question {
    pub fn new(
        source: &'static str,
        header: Option<String>,
        text: String,
        options: Vec<QuestionOption>,
        multi: bool,
        reply: Sender<Answer>,
    ) -> Self {
        let free = options.is_empty();
        let marked = vec![false; options.len()];

        Self {
            source,
            header: header.unwrap_or_default(),
            text,
            options,
            multi,
            selected: 0,
            marked,
            free,
            editor: Editor::new(),
            width: 60,
            reply,
        }
    }

    /// 可选行数：候选 + 一行「其他…」。
    pub fn rows(&self) -> usize {
        self.options.len() + 1
    }

    pub fn handle(&mut self, action: Action) -> OverlayOutcome {
        if self.free {
            return self.handle_free(action);
        }

        self.handle_options(action)
    }

    /// 自由输入模式：正文用编辑器那一套（折行、CJK 光标、多行）。
    fn handle_free(&mut self, action: Action) -> OverlayOutcome {
        let width = usize::from(self.width);

        match action {
            Action::Cancel => OverlayOutcome::Answer(Answer::default()),
            Action::Submit => self.submit_free(),
            Action::Newline => {
                self.editor.newline();
                OverlayOutcome::None
            }
            Action::Paste(text) => {
                self.editor.insert_str(&text.replace("\r\n", "\n"));
                OverlayOutcome::None
            }
            Action::Insert(ch) => {
                self.editor.insert_char(ch);
                OverlayOutcome::None
            }
            Action::Backspace => {
                self.editor.backspace();
                OverlayOutcome::None
            }
            Action::Delete => {
                self.editor.delete();
                OverlayOutcome::None
            }
            Action::MoveLeft => {
                self.editor.move_left();
                OverlayOutcome::None
            }
            Action::MoveRight => {
                self.editor.move_right();
                OverlayOutcome::None
            }
            Action::MoveUp | Action::ScrollUp => {
                self.editor.move_up(width);
                OverlayOutcome::None
            }
            Action::MoveDown | Action::ScrollDown => {
                self.editor.move_down(width);
                OverlayOutcome::None
            }
            Action::LineStart => {
                self.editor.move_line_start(width);
                OverlayOutcome::None
            }
            Action::LineEnd => {
                self.editor.move_line_end(width);
                OverlayOutcome::None
            }
            // Tab / Shift+Tab 回到候选（没有候选时无处可回）
            Action::Next | Action::Prev if !self.options.is_empty() => {
                self.free = false;
                OverlayOutcome::None
            }
            _ => OverlayOutcome::None,
        }
    }

    /// 自由输入提交：空内容等于跳过（不中断轮，模型改道）。
    fn submit_free(&mut self) -> OverlayOutcome {
        let text = self.editor.take().trim().to_string();

        if text.is_empty() {
            return OverlayOutcome::Answer(Answer::default());
        }

        OverlayOutcome::Answer(Answer {
            chosen: Vec::new(),
            text: Some(text),
        })
    }

    /// 候选模式。
    fn handle_options(&mut self, action: Action) -> OverlayOutcome {
        match action {
            Action::Cancel => OverlayOutcome::Answer(Answer::default()),
            Action::MoveUp | Action::Prev | Action::ScrollUp => {
                self.select(-1);
                OverlayOutcome::None
            }
            Action::MoveDown | Action::Next | Action::ScrollDown => {
                self.select(1);
                OverlayOutcome::None
            }
            Action::Submit => self.submit_option(),
            // 空格勾选（仅多选有意义）
            Action::Insert(' ') => {
                if self.multi {
                    self.toggle();
                }
                OverlayOutcome::None
            }
            // 数字直选：单选直接提交，多选只勾选
            Action::Insert(ch) if ch.is_ascii_digit() => self.pick_digit(ch),
            // 其余可打印字符：直接开始自由输入（等于选中「其他…」）
            Action::Insert(ch) => {
                self.free = true;
                self.editor.insert_char(ch);
                OverlayOutcome::None
            }
            Action::Paste(text) => {
                self.free = true;
                self.editor.insert_str(&text.replace("\r\n", "\n"));
                OverlayOutcome::None
            }
            _ => OverlayOutcome::None,
        }
    }

    fn submit_option(&mut self) -> OverlayOutcome {
        // 落在「其他…」这一行：切到自由输入
        if self.selected >= self.options.len() {
            self.free = true;

            return OverlayOutcome::None;
        }

        if self.multi {
            let chosen: Vec<String> = self
                .options
                .iter()
                .zip(&self.marked)
                .filter(|(_, marked)| **marked)
                .map(|(option, _)| option.label.clone())
                .collect();

            if chosen.is_empty() {
                // 一个都没勾：Enter 先把当前项勾上，避免"按了没反应"
                self.marked[self.selected] = true;

                return OverlayOutcome::None;
            }

            return OverlayOutcome::Answer(Answer { chosen, text: None });
        }

        let label = self.options[self.selected].label.clone();

        OverlayOutcome::Answer(Answer {
            chosen: vec![label],
            text: None,
        })
    }

    fn toggle(&mut self) {
        if let Some(marked) = self.marked.get_mut(self.selected) {
            *marked = !*marked;
        }
    }

    fn pick_digit(&mut self, digit: char) -> OverlayOutcome {
        let Some(index) = digit
            .to_digit(10)
            .filter(|value| *value >= 1)
            .map(|value| value as usize - 1)
        else {
            return OverlayOutcome::None;
        };

        if index >= self.options.len() {
            return OverlayOutcome::None;
        }

        self.selected = index;

        if self.multi {
            self.marked[index] = true;

            return OverlayOutcome::None;
        }

        self.submit_option()
    }

    fn select(&mut self, step: isize) {
        let rows = self.rows() as isize;

        self.selected = (self.selected as isize + step).rem_euclid(rows) as usize;
    }
}

/// 参数面板里的一行：一个可调参数。
///
/// 加一个参数 = 在 [`Params::ROWS`] 的 `match` 里加一个分支、把 `ROWS` +1 ——
/// 面板本身不认识具体参数，只按行号问标题与当前值。
const ROWS: usize = 2;

/// 输出上限的可选档位；`None` 是"交给服务端默认"。
const MAX_TOKENS_CHOICES: &[Option<u32>] = &[
    None,
    Some(2048),
    Some(4096),
    Some(8192),
    Some(16384),
    Some(32768),
    Some(65536),
];

/// 模型参数：运行时能改的后端参数，改完立即生效。
pub struct Params {
    /// 正在编辑的值（打开时从模型取快照，之后随面板上的改动走）。
    pub options: ModelOptions,
    /// 选中行。
    pub selected: usize,
}

impl Params {
    pub fn new(options: ModelOptions) -> Self {
        Self {
            options,
            selected: 0,
        }
    }

    /// 行数。
    pub const fn rows(&self) -> usize {
        ROWS
    }

    /// 第 `index` 行的标题。
    pub fn title(index: usize) -> &'static str {
        if index == 0 {
            "推理档位"
        } else {
            "输出上限"
        }
    }

    /// 第 `index` 行当前值的显示文本。
    pub fn value(&self, index: usize) -> String {
        if index == 0 {
            return self.options.reasoning.name().to_string();
        }

        match self.options.max_tokens {
            None => "服务端默认".to_string(),
            Some(tokens) => format!("{tokens} token"),
        }
    }

    /// 挪一格选中行（首尾循环）。
    fn select(&mut self, step: isize) {
        let next = (self.selected as isize + step).rem_euclid(ROWS as isize) as usize;
        self.selected = next;
    }

    /// 改选中行的值（首尾循环）。
    fn cycle(&mut self, step: isize) {
        if self.selected == 0 {
            self.options.reasoning = self.options.reasoning.cycle(step);

            return;
        }

        let current = MAX_TOKENS_CHOICES
            .iter()
            .position(|choice| *choice == self.options.max_tokens)
            .unwrap_or(0);
        let next = (current as isize + step).rem_euclid(MAX_TOKENS_CHOICES.len() as isize) as usize;
        self.options.max_tokens = MAX_TOKENS_CHOICES[next];
    }

    pub fn handle(&mut self, action: Action) -> OverlayOutcome {
        match action {
            Action::Cancel | Action::Palette | Action::Submit => OverlayOutcome::Close,

            // ↑↓ 选行：面板是纵向列表，与其它叠层一致
            Action::MoveUp | Action::ScrollUp => {
                self.select(-1);
                OverlayOutcome::None
            }
            Action::MoveDown | Action::ScrollDown => {
                self.select(1);
                OverlayOutcome::None
            }

            // ←→ / Tab 改值：改完立刻交给宿主应用
            Action::MoveLeft | Action::Prev => {
                self.cycle(-1);
                OverlayOutcome::Configure(self.options)
            }
            Action::MoveRight | Action::Next => {
                self.cycle(1);
                OverlayOutcome::Configure(self.options)
            }

            _ => OverlayOutcome::None,
        }
    }
}

/// 一个叠层。
pub enum Overlay {
    Palette(Palette),
    Picker(Picker),
    Params(Params),
    Approval(Approval),
    Question(Question),
}

impl Overlay {
    pub fn handle(&mut self, action: Action) -> OverlayOutcome {
        match self {
            Self::Palette(palette) => palette.handle(action),
            Self::Picker(picker) => picker.handle(action),
            Self::Params(params) => params.handle(action),
            Self::Approval(approval) => approval.handle(action),
            Self::Question(question) => question.handle(action),
        }
    }

    /// 叠层被丢弃时的兜底：交互请求必须回一个答复，否则对话线程永远等下去。
    ///
    /// 授权回「拒绝」，提问回「跳过」（空答案）—— 两边都不终止轮，模型会改道。
    pub fn dismiss(&self) {
        match self {
            Self::Approval(approval) => {
                let _ = approval.reply.send(Decision::Deny);
            }
            Self::Question(question) => {
                let _ = question.reply.send(Answer::default());
            }
            _ => {}
        }
    }
}
