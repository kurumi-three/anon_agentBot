//! 界面会话：装配依赖 → 进终端 → 主循环。
//!
//! 依赖只有两个服务：事件服务（挂界面监听器）与模型目录（取生成模型）。
//! 对话在后台线程跑，进展经 channel 回到界面线程 —— 界面从不阻塞等模型。

use std::io;
use std::sync::Arc;
use std::sync::mpsc::{Receiver, Sender, channel};
use std::time::Duration;

use crossterm::event::{
    self, Event as TerminalEvent, KeyEventKind, MouseButton, MouseEvent, MouseEventKind,
};
use harness_api::context::event::{AssistantMessage, UserMessage};
use harness_api::event::agent::{TurnEnd, TurnStart};
use harness_api::event::{Event as BusEvent, EventId, EventListener, EventService};
use harness_api::model::{KEY_LLM, ModelRef, ModelService};
use harness_api::priority::Priority;

use super::app::{Action, App, Effect, UiEvent};
use super::input;
use super::terminal::Terminal;
use super::view;
use crate::agent::Agent;
use crate::service;

/// 事件轮询的最长阻塞时间：兼作对话线程进展的检查节奏。
const TICK: Duration = Duration::from_millis(33);

pub struct Session {
    terminal: Terminal,
    app: App,
    agent: Arc<Agent>,
    receiver: Receiver<UiEvent>,
}

impl Session {
    pub fn open() -> Result<Self, String> {
        let events = unsafe { service::get::<dyn EventService>() }
            .ok_or("事件服务不可用（harness:event）")?;

        let models = unsafe { service::get::<dyn ModelService>() }
            .ok_or("模型目录不可用（harness:model）")?;

        // canonical key 上恒有降级默认件，取不到只可能是目录被整个换掉了
        let Some(ModelRef::Llm(model)) = models.get(KEY_LLM) else {
            return Err("模型目录里没有生成模型（harness:llm）".to_string());
        };

        // 监听器必须是 `&'static`：把发送端交给它，进程生命周期内只有这一个
        let (sender, receiver) = channel();
        let listener: &'static UiListener = Box::leak(Box::new(UiListener { sender }));

        for id in [
            EventId::of::<TurnStart>(),
            EventId::of::<UserMessage>(),
            EventId::of::<AssistantMessage>(),
            EventId::of::<TurnEnd>(),
        ] {
            events.register(id, Priority::Normal, listener);
        }

        let agent = Agent::new(model, events);
        let app = App::new(agent.model_label(), agent.is_live());

        // 全屏之后标准输出就是画面本身：日志只留文件去处
        crate::logging::mute_console();

        let terminal = Terminal::enter().map_err(|error| error.to_string())?;

        Ok(Self {
            terminal,
            app,
            agent: Arc::new(agent),
            receiver,
        })
    }

    pub fn run(&mut self) -> io::Result<()> {
        let mut dirty = true;

        loop {
            // 对话线程的进展：每个 tick 取空一次
            if Session::drain(&self.receiver, &mut self.app) {
                dirty = true;
            }

            // 线程没了、这一轮却没结束：不能一直停在"等待模型…"
            if self.app.turn_vanished() {
                dirty = true;
            }

            if dirty {
                let Session { terminal, app, .. } = self;
                terminal.draw(|frame| view::draw(frame, app))?;
                dirty = false;
            }

            if self.app.quit {
                return Ok(());
            }

            if !event::poll(TICK)? {
                continue;
            }

            // 把队列里的事件一次吃完再重绘，避免每个按键都全量重画
            loop {
                self.handle(event::read()?);

                if self.app.quit || !event::poll(Duration::ZERO)? {
                    break;
                }
            }

            dirty = true;
        }
    }

    /// 一个终端事件 → 状态机动作。鼠标与粘贴都在这里落地。
    fn handle(&mut self, event: TerminalEvent) {
        match event {
            TerminalEvent::Key(key) => {
                // 部分终端会成对上报按下与抬起，只处理按下与重复
                if !matches!(key.kind, KeyEventKind::Press | KeyEventKind::Repeat) {
                    return;
                }

                let action = input::map(key);

                let Some(Effect::Submit(text)) = self.app.apply(action) else {
                    return;
                };

                // 模型调用可能几十秒：每轮开一个后台线程，界面照常响应
                let agent = Arc::clone(&self.agent);
                self.app.turn = Some(std::thread::spawn(move || agent.say(&text)));
            }
            TerminalEvent::Paste(text) => {
                self.app.apply(Action::Paste(text));
            }
            TerminalEvent::Mouse(mouse) => self.mouse(mouse),
            _ => {}
        }
    }

    /// 鼠标：滚轮滚动对话区，左键点击把光标放到点击处。
    fn mouse(&mut self, mouse: MouseEvent) {
        match mouse.kind {
            MouseEventKind::ScrollUp => {
                self.app.apply(Action::ScrollUp);
            }
            MouseEventKind::ScrollDown => {
                self.app.apply(Action::ScrollDown);
            }
            MouseEventKind::Down(MouseButton::Left) => self.app.click(mouse.column, mouse.row),
            _ => {}
        }
    }

    /// 把对话线程的进展取空（非阻塞）；返回是否取到了内容。
    fn drain(receiver: &Receiver<UiEvent>, app: &mut App) -> bool {
        let mut changed = false;

        while let Ok(event) = receiver.try_recv() {
            app.apply_ui(event);
            changed = true;
        }

        changed
    }
}

/// 界面监听器：只把事件翻译成界面事件，界面线程每个 tick 取空。
struct UiListener {
    sender: Sender<UiEvent>,
}

impl EventListener for UiListener {
    fn on_event(&self, event: &mut dyn BusEvent) {
        // 界面已经退出时发送失败是正常情况，丢掉即可
        if let Some(message) = translate(event) {
            let _ = self.sender.send(message);
        }
    }
}

/// 事件 → 界面事件；界面不关心的事件返回 `None`。
///
/// 这里的 downcast 能用，是因为监听器与事件类型都在**进程内**（跨 dylib 的插件监听器
/// 读不到事件字段，`TypeId` 只在单个编译产物内唯一）。
fn translate(event: &mut dyn BusEvent) -> Option<UiEvent> {
    let any = event.as_any_mut();

    if let Some(start) = any.downcast_ref::<TurnStart>() {
        return Some(UiEvent::TurnStarted { turn: start.turn });
    }

    if let Some(user) = any.downcast_ref::<UserMessage>() {
        return Some(UiEvent::UserText {
            text: user.message.content.clone().unwrap_or_default(),
        });
    }

    if let Some(assistant) = any.downcast_ref::<AssistantMessage>() {
        return Some(UiEvent::AssistantText {
            text: assistant.message.content.clone().unwrap_or_default(),
            usage: assistant.usage,
        });
    }

    if let Some(end) = any.downcast_ref::<TurnEnd>() {
        return Some(UiEvent::TurnFinished {
            reason: end.reason,
            error: end.error.clone(),
        });
    }

    None
}
