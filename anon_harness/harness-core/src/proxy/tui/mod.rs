//! 宿主内置的 TUI 启动代理：全屏两栏界面（左栏上=对话记录、下=输入框，右栏=信息栏）。
//!
//! 职责边界：**代理自行装配并自行驱动**（见 `docs/harness-agent-loop.md` 5.1）——
//! `Proxy::start(&self)` 的签名保持不变，agent 相关的装配将来都在本模块内部完成。
//!
//! 当前处于**界面骨架**阶段：对话层尚未接线，`Enter` 提交只回一条占位响应；
//! 右栏信息栏是纯文本占位，等实际设计落地后替换。
//!
//! # 文件分工
//!
//! - 本文件：代理身份 + 事件循环 + 终端生命周期编排；
//! - [`terminal`]：终端进入与恢复（备用屏、raw mode、粘贴、鼠标、panic 兜底）；
//! - [`app`]：`AppState` 与 reducer（`Action` → 状态迁移）；
//! - [`editor`]：多行输入编辑器（文本、光标、视觉行、粘贴）；
//! - [`input`]：按键 → `Action`；
//! - [`render`]：`AppState` → 画面（两栏布局）；
//! - [`wrap`]：按显示宽度折行的公共算法（编辑器与渲染共用）；
//! - [`debug`]：`HARNESS_TUI_DEBUG=1` 时的事件日志（排查"按键到没到"）。

mod app;
mod debug;
mod editor;
mod input;
mod render;
mod terminal;
mod wrap;

use std::io::{self, IsTerminal};
use std::time::Duration;

use crossterm::event::{self, Event, KeyEventKind, MouseButton, MouseEvent, MouseEventKind};
use harness_api::NamespacedKey;
use harness_api::proxy::{Proxy, ProxyIdentity};

use self::app::{Action, AppState};
use self::terminal::Terminal;

/// 内置单例：代理以 `&'static` 形式注册，所以用静态量。
pub static TUI: TuiProxy = TuiProxy;

pub struct TuiProxy;

impl Proxy for TuiProxy {
    fn start(&self) {
        if let Err(error) = TuiProxy::run() {
            eprintln!("[宿主] TUI 退出：{error}");
        }
    }
}

impl ProxyIdentity for TuiProxy {
    /// 内置代理的命名空间统一用宿主名 `harness`。
    const NAME: NamespacedKey = NamespacedKey::new("harness", "tui");
}

/// 事件轮询的最长阻塞时间：兼作将来外部事件（流式增量）的检查节奏。
const TICK: Duration = Duration::from_millis(33);

impl TuiProxy {
    /// 进终端 → 跑事件循环。终端恢复由 [`Terminal`] 的 `Drop` 与 panic hook 兜住。
    fn run() -> io::Result<()> {
        terminal::install_panic_hook();
        TuiProxy::warn_about_environment();

        let mut terminal = Terminal::enter()?;
        let mut app = AppState::new();

        TuiProxy::event_loop(&mut terminal, &mut app)
    }

    /// 进入全屏前提示两类"看着像 bug 的环境问题"，避免用户以为程序坏了。
    fn warn_about_environment() {
        // IDE 的 Run 窗口常常不是终端：界面能画，但按键根本送不进来
        if !io::stdin().is_terminal() {
            eprintln!(
                "[宿主] 提示：标准输入不是终端。若按键无反应，请改用系统终端运行\n\
                 （IDE 的 Run 窗口需要开启 \"Emulate terminal in output console\"）。"
            );
        }

        if debug::is_enabled() {
            eprintln!("[宿主] 事件诊断已开启，日志：{}", debug::path_display());
        }
    }

    /// 主循环：按需重绘 + 同批事件合并（一个事件批次最多画一帧）。
    fn event_loop(terminal: &mut Terminal, app: &mut AppState) -> io::Result<()> {
        let mut dirty = true;

        loop {
            if dirty {
                terminal.draw(|frame| render::draw(frame, app))?;
                dirty = false;
            }

            if app.should_quit {
                return Ok(());
            }

            if !event::poll(TICK)? {
                continue;
            }

            // 把队列里的事件一次吃完再重绘，避免每个按键都全量重画
            loop {
                TuiProxy::handle(event::read()?, app);

                if app.should_quit || !event::poll(Duration::ZERO)? {
                    break;
                }
            }

            dirty = true;
        }
    }

    /// 一个终端事件 → 应用动作。鼠标与粘贴都在这里落地。
    fn handle(event: Event, app: &mut AppState) {
        match event {
            Event::Key(key) => {
                // 部分终端（Windows）会成对上报按下与抬起，只处理按下与重复
                if !TuiProxy::is_press(key.kind) {
                    debug::log(&format!("忽略按键（{:?}）：{key:?}", key.kind));
                    return;
                }

                let action = input::map(key);

                // 日志里同时留"原始按键"与"翻译结果"：前者判断事件到没到，后者判断映射对不对
                debug::log(&format!("按键：{key:?} → {action:?}"));
                app.apply(action);
            }
            Event::Mouse(mouse) => {
                debug::log(&format!("鼠标：{mouse:?}"));
                TuiProxy::handle_mouse(mouse, app);
            }
            Event::Paste(text) => {
                // 只记长度：粘贴内容可能很长，也可能含隐私
                debug::log(&format!("粘贴：{} 个字符", text.chars().count()));
                app.apply(Action::Paste(text));
            }
            other => debug::log(&format!("其他事件：{other:?}")),
        }
    }

    /// 鼠标：滚轮滚动对话区，左键点击把光标放到点击处。
    fn handle_mouse(mouse: MouseEvent, app: &mut AppState) {
        match mouse.kind {
            MouseEventKind::ScrollUp => app.apply(Action::ScrollUp),
            MouseEventKind::ScrollDown => app.apply(Action::ScrollDown),
            MouseEventKind::Down(MouseButton::Left) => app.click(mouse.column, mouse.row),
            _ => {}
        }
    }

    /// 部分终端（Windows）会成对上报按下与抬起，只处理按下与重复。
    fn is_press(kind: KeyEventKind) -> bool {
        matches!(kind, KeyEventKind::Press | KeyEventKind::Repeat)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crossterm::event::{KeyCode, KeyEvent, KeyModifiers};

    fn key(code: KeyCode) -> KeyEvent {
        KeyEvent::new(code, KeyModifiers::NONE)
    }

    #[test]
    fn keys_become_editor_content() {
        let mut app = AppState::new();

        TuiProxy::handle(Event::Key(key(KeyCode::Char('a'))), &mut app);

        assert_eq!(app.editor.text(), "a");
    }

    #[test]
    fn release_events_are_ignored() {
        let mut app = AppState::new();
        let mut release = key(KeyCode::Char('a'));
        release.kind = KeyEventKind::Release;

        TuiProxy::handle(Event::Key(release), &mut app);

        assert!(app.editor.is_empty(), "抬起事件不该产生输入");
    }

    #[test]
    fn paste_goes_in_as_a_whole_block() {
        let mut app = AppState::new();

        TuiProxy::handle(Event::Paste("第一行\n第二行".to_string()), &mut app);

        assert_eq!(app.editor.text(), "第一行\n第二行");
    }

    #[test]
    fn scroll_wheel_moves_the_transcript() {
        let mut app = AppState::new();
        app.viewport = 5;

        TuiProxy::handle(
            Event::Mouse(MouseEvent {
                kind: MouseEventKind::ScrollUp,
                column: 1,
                row: 1,
                modifiers: KeyModifiers::NONE,
            }),
            &mut app,
        );

        assert!(!app.follow, "滚轮上滚应当解除跟随");
    }

    #[test]
    fn clicking_the_input_area_moves_the_cursor() {
        let mut app = AppState::new();

        for ch in "abcd".chars() {
            app.editor.insert_char(ch);
        }

        // 模拟渲染回填的输入框区域：内容从 (2, 10) 起，宽 20
        app.input_area = ratatui::layout::Rect::new(2, 10, 20, 1);
        app.input_scroll = 0;

        TuiProxy::handle(
            Event::Mouse(MouseEvent {
                kind: MouseEventKind::Down(MouseButton::Left),
                column: 4,
                row: 10,
                modifiers: KeyModifiers::NONE,
            }),
            &mut app,
        );

        app.apply(Action::Insert('X'));

        assert_eq!(app.editor.text(), "abXcd", "点击处成为新的光标位置");
    }

    #[test]
    fn clicking_outside_the_input_area_keeps_the_cursor() {
        let mut app = AppState::new();

        for ch in "ab".chars() {
            app.editor.insert_char(ch);
        }

        app.input_area = ratatui::layout::Rect::new(2, 10, 20, 1);

        TuiProxy::handle(
            Event::Mouse(MouseEvent {
                kind: MouseEventKind::Down(MouseButton::Left),
                column: 4,
                row: 3,
                modifiers: KeyModifiers::NONE,
            }),
            &mut app,
        );

        app.apply(Action::Insert('X'));

        assert_eq!(app.editor.text(), "abX", "点对话区不该动输入光标");
    }
}
