//! 宿主内置的 TUI 启动代理：全屏两栏界面（左栏上=对话记录、下=输入框，右栏=信息栏）。
//!
//! 职责边界：**代理自行装配并自行驱动**（见 `docs/harness-agent-loop.md` 5.1）——
//! 对话的装配就在本模块内完成，`Proxy::start(&self)` 的签名保持不变。
//!
//! 当前接的是**最简单轮对话**：`Enter` 提交 → 后台线程发事件并调用模型 → 事件经
//! [`bridge`] 回到界面线程 → reducer 追加消息块。
//! 上下文历史由 [`crate::agent`] 跨轮持有；工具与流式还没有。
//!
//! # 文件分工
//!
//! - 本文件：代理身份 + 装配（事件服务 / 界面桥 / 模型）+ 事件循环；
//! - [`bridge`]：对话线程的事件 → 界面线程的 [`UiEvent`]（单向 channel）；
//! - [`terminal`]：终端进入与恢复（备用屏、raw mode、粘贴、鼠标、panic 兜底）；
//! - [`app`]：`AppState` 与 reducer（`Action` / `UiEvent` → 状态迁移）；
//! - [`editor`]：多行输入编辑器（文本、光标、视觉行、粘贴）；
//! - [`input`]：按键 → `Action`；
//! - [`render`]：`AppState` → 画面（两栏布局）；
//! - [`wrap`]：按显示宽度折行的公共算法（编辑器与渲染共用）；
//! - [`debug`]：`HARNESS_TUI_DEBUG=1` 时的事件日志（排查"按键到没到"）。

mod app;
mod bridge;
mod debug;
mod editor;
mod input;
mod render;
mod terminal;
mod wrap;

use std::io::{self, IsTerminal};
use std::sync::Arc;
use std::sync::mpsc::Receiver;
use std::time::Duration;

use crossterm::event::{self, Event, KeyEventKind, MouseButton, MouseEvent, MouseEventKind};
use harness_api::NamespacedKey;
use harness_api::event::EventService;
use harness_api::model::{KEY_LLM, ModelRef, ModelService};
use harness_api::proxy::{Proxy, ProxyIdentity};

use self::app::{Action, AppState, Effect, UiEvent};
use self::terminal::Terminal;
use crate::agent::Agent;
use crate::service;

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
    /// 装配对话：装界面通道、取事件服务、挂监听器、从模型目录取生成模型。
    ///
    /// 模型不是在这里造的：**谁在位由模型目录决定**（配置装配或插件登记），
    /// 这里只按 canonical key 取用。换后端因此不需要改本模块。
    fn assemble() -> Result<(Arc<Agent>, Receiver<UiEvent>), String> {
        // 通道先装：监听器在被注册的那一刻起就可能收到事件
        let Some(receiver) = bridge::install() else {
            return Err("界面事件通道已安装过（TUI 只能进一次）".to_string());
        };

        let events = unsafe { service::get::<dyn EventService>() }
            .ok_or("事件服务不可用：服务表里没有 harness:event")?;

        if !bridge::register(events) {
            return Err("界面监听器注册被拒".to_string());
        }

        let models = unsafe { service::get::<dyn ModelService>() }
            .ok_or("模型目录不可用：服务表里没有 harness:model")?;

        // canonical key 上恒有降级默认件，所以"取不到"只可能是目录被整个换掉了
        let Some(ModelRef::Llm(model)) = models.get(KEY_LLM) else {
            return Err("模型目录里没有生成模型（harness:llm）".to_string());
        };

        Ok((Arc::new(Agent::new(model, events)), receiver))
    }

    /// 进终端 → 跑事件循环。终端恢复由 [`Terminal`] 的 `Drop` 与 panic hook 兜住。
    fn run() -> io::Result<()> {
        terminal::install_panic_hook();
        TuiProxy::warn_about_environment();

        let (agent, receiver) = match TuiProxy::assemble() {
            Ok(assembled) => assembled,
            Err(error) => {
                eprintln!("[宿主] TUI 无法装配对话：{error}");
                return Ok(());
            }
        };

        let mut terminal = Terminal::enter()?;
        let mut app = AppState::new();
        // 没有真后端时不起个假的：提交会走失败路径，界面把原因显示出来
        let mode = if agent.is_live() {
            ""
        } else {
            "（未配置模型，提交会报缺后端）"
        };

        app.status = format!("就绪{mode}：{}", agent.model_label());

        TuiProxy::event_loop(&mut terminal, &mut app, &agent, &receiver)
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

    /// 主循环：先取对话进展，再按需重绘，最后处理终端事件（同批合并，最多画一帧）。
    fn event_loop(
        terminal: &mut Terminal,
        app: &mut AppState,
        agent: &Arc<Agent>,
        receiver: &Receiver<UiEvent>,
    ) -> io::Result<()> {
        let mut dirty = true;

        loop {
            // 对话线程的进展：每个 tick 取空一次
            if TuiProxy::drain(receiver, app) {
                dirty = true;
            }

            // 线程没了、这一轮却没结束：不能一直停在"等待模型…"
            if app.turn_thread_vanished() {
                dirty = true;
            }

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
                TuiProxy::handle(event::read()?, app, agent);

                if app.should_quit || !event::poll(Duration::ZERO)? {
                    break;
                }
            }

            dirty = true;
        }
    }

    /// 把对话线程的进展取空（非阻塞）；返回是否取到了内容。
    fn drain(receiver: &Receiver<UiEvent>, app: &mut AppState) -> bool {
        let mut changed = false;

        while let Ok(event) = receiver.try_recv() {
            app.apply_ui_event(event);
            changed = true;
        }

        changed
    }

    /// 一个终端事件 → 应用动作。鼠标与粘贴都在这里落地。
    fn handle(event: Event, app: &mut AppState, agent: &Arc<Agent>) {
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
                TuiProxy::apply(action, app, agent);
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

    /// 应用动作，并把需要落地的效果交给对话线程。
    ///
    /// 模型调用可能几十秒，**不能在界面线程里等** —— 每轮开一个后台线程，
    /// 期间界面照常响应（只是会拦下重复提交）。
    fn apply(action: Action, app: &mut AppState, agent: &Arc<Agent>) {
        let Some(Effect::Submit(text)) = app.apply(action) else {
            return;
        };

        let agent = Arc::clone(agent);

        // 句柄要留着：线程万一被模型实现里的 panic 带走，事件循环才能发现并给出解释
        app.turn_thread = Some(std::thread::spawn(move || agent.say(&text)));
    }

    /// 鼠标：滚轮滚动对话区，左键点击把光标放到点击处。
    fn handle_mouse(mouse: MouseEvent, app: &mut AppState) {
        match mouse.kind {
            MouseEventKind::ScrollUp => {
                app.apply(Action::ScrollUp);
            }
            MouseEventKind::ScrollDown => {
                app.apply(Action::ScrollDown);
            }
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

    /// 测试用 agent：目录里的降级件 + 宿主默认事件服务（不联网、不起线程）。
    fn agent() -> Arc<Agent> {
        let models = &*crate::model::DEFAULT_SERVICE;
        let Some(ModelRef::Llm(model)) = models.get(KEY_LLM) else {
            panic!("canonical 生成 key 应当恒有默认件");
        };

        Arc::new(Agent::new(model, &*crate::event::DEFAULT_SERVICE))
    }

    /// 把终端事件喂给界面：测试里不带真实对话线程。
    fn send(event: Event, app: &mut AppState) {
        TuiProxy::handle(event, app, &agent());
    }

    #[test]
    fn keys_become_editor_content() {
        let mut app = AppState::new();

        send(Event::Key(key(KeyCode::Char('a'))), &mut app);

        assert_eq!(app.editor.text(), "a");
    }

    #[test]
    fn release_events_are_ignored() {
        let mut app = AppState::new();
        let mut release = key(KeyCode::Char('a'));
        release.kind = KeyEventKind::Release;

        send(Event::Key(release), &mut app);

        assert!(app.editor.is_empty(), "抬起事件不该产生输入");
    }

    #[test]
    fn paste_goes_in_as_a_whole_block() {
        let mut app = AppState::new();

        send(Event::Paste("第一行\n第二行".to_string()), &mut app);

        assert_eq!(app.editor.text(), "第一行\n第二行");
    }

    #[test]
    fn scroll_wheel_moves_the_transcript() {
        let mut app = AppState::new();
        app.viewport = 5;

        send(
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

        send(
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

        send(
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
