//! 界面桥：把对话线程发出的事件搬进界面线程。
//!
//! 事件监听器运行在**发事件的线程**（这里是跑对话的后台线程），它拿不到 `AppState`，
//! 所以只做一件事：把事件翻译成 [`UiEvent`] 推进 channel；界面线程每个 tick 取空它。
//! 这样"界面内容来自事件"这条纪律不需要共享锁就能成立。
//!
//! 跨 dylib 的插件监听器读不到事件字段（`TypeId` 只在单个编译产物内唯一），
//! 这里的 downcast 能用，正因为监听器与事件类型都在**进程内**。

use std::sync::OnceLock;
use std::sync::mpsc::{Receiver, Sender, channel};

use harness_api::Priority;
use harness_api::context::event::{AssistantMessage, UserMessage};
use harness_api::event::agent::{TurnEnd, TurnStart};
use harness_api::event::{Event, EventId, EventListener, EventService};

use super::app::UiEvent;

/// 监听器 → 界面线程的单向通道。
///
/// 监听器必须是 `&'static`，发送端只能放在全局位置；界面只装一次。
static SENDER: OnceLock<Sender<UiEvent>> = OnceLock::new();

/// 安装通道并返回接收端；重复安装返回 `None`（TUI 只允许进一次）。
pub fn install() -> Option<Receiver<UiEvent>> {
    let (sender, receiver) = channel();

    SENDER.set(sender).ok()?;

    Some(receiver)
}

/// 把界面监听器挂到四个对话事件上；任一注册被拒即返回 `false`。
pub fn register(events: &dyn EventService) -> bool {
    let ids = [
        EventId::of::<TurnStart>(),
        EventId::of::<UserMessage>(),
        EventId::of::<AssistantMessage>(),
        EventId::of::<TurnEnd>(),
    ];

    ids.into_iter()
        .all(|id| events.register(id, Priority::Normal, &UI_LISTENER))
}

/// 界面监听器：只翻译，不处理。
static UI_LISTENER: UiListener = UiListener;

struct UiListener;

impl EventListener for UiListener {
    fn on_event(&self, event: &mut dyn Event) {
        let Some(sender) = SENDER.get() else {
            return;
        };

        // 界面已经退出时发送失败是正常情况，丢掉即可
        if let Some(message) = translate(event) {
            let _ = sender.send(message);
        }
    }
}

/// 事件 → 界面事件；不是界面关心的事件就返回 `None`。
fn translate(event: &mut dyn Event) -> Option<UiEvent> {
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
