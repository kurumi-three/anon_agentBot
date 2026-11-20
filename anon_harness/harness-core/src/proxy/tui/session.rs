//! 界面会话：装配依赖 → 进终端 → 主循环。
//!
//! 依赖是几个服务：事件服务（挂界面监听器）、模型目录（取生成模型）、
//! 工具与提示容器（各自进 `Agent`）。
//! 对话在后台线程跑，进展经 channel 回到界面线程 —— 界面从不阻塞等模型。

use std::io;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::time::Duration;

use crossterm::event::{
    self, Event as TerminalEvent, KeyEventKind, MouseButton, MouseEvent, MouseEventKind,
};
use harness_api::context::ToolCall;
use harness_api::context::event::{AssistantMessage, ToolResult, UserMessage};
use harness_api::event::agent::{QuestionRequested, ToolCallRequested, TurnEnd, TurnStart};
use harness_api::event::{Event as BusEvent, EventId, EventListener, EventService};
use harness_api::model::{Delta, KEY_LLM, ModelOptions, ModelRef, ModelService};
use harness_api::priority::Priority;
use harness_api::prompt::PromptService;
use harness_api::provider::{LoadSpec, ProviderService};
use harness_api::tool::ToolService;

use super::app::{Action, App, Effect, UiEvent};
use super::input;
use super::markdown::Cache;
use super::overlay::Decision;
use super::terminal::Terminal;
use super::view;
use crate::agent::Agent;
use crate::service;

/// 事件轮询的最长阻塞时间：兼作对话线程进展的检查节奏。
const TICK: Duration = Duration::from_millis(33);

pub struct Session {
    terminal: Terminal,
    app: App,
    /// 正文排版缓存：只有内容或宽度变了的块才重算（流式时只管正在长的那一块）。
    cache: Cache,
    agent: Arc<Agent>,
    receiver: Receiver<UiEvent>,
    /// 提交线程用它把流式增量送回来（监听器那份发送端在 `UiListener` 里）。
    sender: Sender<UiEvent>,
    /// 提供商容器：后端选择器装载时用。
    providers: Option<&'static dyn ProviderService>,
    /// 模型目录：切换后端后把新模型登记回 `harness:llm`。
    models: &'static dyn ModelService,
    /// 与 `App` 共享的"本次会话总是允许"开关。
    always_allow: Arc<AtomicBool>,
}

impl Session {
    pub fn open() -> Result<Self, String> {
        let events = unsafe { service::get::<dyn EventService>() }
            .ok_or("事件服务不可用（harness:event）")?;

        let models = unsafe { service::get::<dyn ModelService>() }
            .ok_or("模型目录不可用（harness:model）")?;

        let tools =
            unsafe { service::get::<dyn ToolService>() }.ok_or("工具容器不可用（harness:tool）")?;

        let prompts = unsafe { service::get::<dyn PromptService>() }
            .ok_or("系统提示容器不可用（harness:prompt）")?;

        let providers = unsafe { service::get::<dyn ProviderService>() };
        let backends = match providers {
            Some(container) => container.kinds(),
            None => Vec::new(),
        };

        // canonical key 上恒有降级默认件，取不到只可能是目录被整个换掉了
        let Some(ModelRef::Llm(model)) = models.get(KEY_LLM) else {
            return Err("模型目录里没有生成模型（harness:llm）".to_string());
        };

        // 监听器必须是 `&'static`：把发送端交给它，进程生命周期内只有这一个
        let (sender, receiver) = channel();
        let stream_sender = sender.clone();
        let listener: &'static UiListener = Box::leak(Box::new(UiListener { sender }));

        for id in [
            EventId::of::<TurnStart>(),
            EventId::of::<UserMessage>(),
            EventId::of::<AssistantMessage>(),
            EventId::of::<ToolCallRequested>(),
            EventId::of::<ToolResult>(),
            EventId::of::<TurnEnd>(),
        ] {
            events.register(id, Priority::Normal, listener);
        }

        // 提问监听器：把事件投到界面通道，并在 `on_event` 里等用户作答 ——
        // 派发方（工具）的 `emit` 因此同步等待，对话线程停在这里，界面线程照常绘制。
        let questions: &'static QuestionListener = Box::leak(Box::new(QuestionListener {
            sender: stream_sender.clone(),
        }));

        events.register(
            EventId::of::<QuestionRequested>(),
            Priority::Normal,
            questions,
        );

        let agent = Agent::new(model, events, tools, prompts);
        let always_allow = Arc::new(AtomicBool::new(false));
        let mut app = App::new(
            agent.model_label(),
            agent.is_live(),
            backends,
            Arc::clone(&always_allow),
        );
        app.model_options = match models.get(KEY_LLM) {
            Some(ModelRef::Llm(model)) => model.options(),
            _ => None,
        };

        // 全屏之后标准输出就是画面本身：日志只留文件去处
        crate::logging::mute_console();

        let terminal = Terminal::enter().map_err(|error| error.to_string())?;

        Ok(Self {
            terminal,
            app,
            cache: Cache::new(),
            agent: Arc::new(agent),
            receiver,
            sender: stream_sender,
            providers,
            models,
            always_allow,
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
                let Session {
                    terminal,
                    app,
                    cache,
                    ..
                } = self;
                terminal.draw(|frame| view::draw(frame, app, cache))?;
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

                // 一轮正在跑时 Esc 是"取消本轮"：置取消标志，由对话线程在步边界收尾。
                // 叠层打开时 Esc 仍然交给叠层（例如拒绝授权弹窗）。
                if action == Action::Cancel && self.app.pending && self.app.overlays.is_empty() {
                    self.agent.cancel_turn();
                    self.app.push_note("已请求取消本轮（当前步骤结束后生效）");

                    return;
                }

                match self.app.apply(action) {
                    Some(Effect::Submit(text)) => self.spawn_turn(text),
                    Some(Effect::SwitchBackend(kind)) => self.switch_backend(&kind),
                    Some(Effect::Configure(options)) => self.configure(options),
                    None => {}
                }
            }
            TerminalEvent::Paste(text) => {
                self.app.apply(Action::Paste(text));
            }
            TerminalEvent::Mouse(mouse) => self.mouse(mouse),
            _ => {}
        }
    }

    /// 起一轮对话：模型调用可能几十秒，界面线程不能等它。
    ///
    /// 流式增量与授权请求都回流到界面通道，和事件走同一条队，顺序天然一致。
    /// 授权是**阻塞**的：对话线程停在 `ToolCallRequested` 之后等界面回决定，
    /// 界面线程照常绘制、照常响应按键。
    fn spawn_turn(&mut self, text: String) {
        let agent = Arc::clone(&self.agent);
        let sender = self.sender.clone();
        let always_allow = Arc::clone(&self.always_allow);

        self.app.turn = Some(std::thread::spawn(move || {
            let mut on_delta = |delta: Delta| {
                let _ = sender.send(UiEvent::Delta(delta));
            };

            let mut approve = |call: &ToolCall| -> bool {
                // 只拦有副作用的工具；"总是允许"打开后不再问
                if !crate::tool::requires_approval(&call.function.name)
                    || always_allow.load(Ordering::Relaxed)
                {
                    return true;
                }

                let (reply, decision) = channel();

                if sender
                    .send(UiEvent::ApprovalRequest {
                        tool: call.function.name.clone(),
                        arguments: call.function.arguments.clone(),
                        reply,
                    })
                    .is_err()
                {
                    // 界面已经退出：当作拒绝，别让这一轮永远悬挂
                    return false;
                }

                matches!(decision.recv(), Ok(Decision::Allow | Decision::AllowAlways))
            };

            agent.say(&text, &mut on_delta, &mut approve);
        }));
    }

    /// 装载并切换生成后端。
    ///
    /// 用**空参数**装载：预设读环境变量与默认值，插件用自己参数的默认值；
    /// 需要目录 / 密钥的后端会报错，原因写进对话记录，界面不崩。
    /// 未登记的 `kind` 由容器统一报 `UnknownKind`，这里不再自己查一遍。
    fn switch_backend(&mut self, kind: &str) {
        let Some(providers) = self.providers else {
            self.app
                .push_note("切换失败：提供商容器不可用（harness:provider）");
            return;
        };

        let spec = LoadSpec {
            dir: None,
            params: String::new(),
        };

        match providers.load(kind, &spec) {
            Ok(ModelRef::Llm(model)) => {
                self.agent.set_model(model);
                let _ = self.models.register(KEY_LLM, ModelRef::Llm(model));
                self.app.model_options = model.options();
                self.app.status = format!("就绪：{}", model.label());
                self.app
                    .push_note(format!("已切换生成后端：{kind}（{}）", model.label()));
            }
            Ok(other) => self.app.push_note(format!(
                "切换失败：「{kind}」装出来的是 {} 能力，不是生成模型",
                other.capability()
            )),
            Err(error) => self.app.push_note(format!("切换「{kind}」失败：{error}")),
        }
    }

    /// 把参数面板改的值应用到当前生成模型。
    ///
    /// 模型自己说了算（`LlmModel::configure`）：拒绝时只提示，不动状态 ——
    /// 界面显示的永远是从模型读回来的那份快照。
    fn configure(&mut self, options: ModelOptions) {
        let Some(ModelRef::Llm(model)) = self.models.get(KEY_LLM) else {
            self.app.push_note("改参数失败：模型目录里没有生成模型");

            return;
        };

        if !model.configure(options) {
            self.app.push_note(format!(
                "这个后端不接受该参数（推理 {} / 输出上限 {:?}）",
                options.reasoning.name(),
                options.max_tokens
            ));

            return;
        }

        self.app.model_options = model.options();
        self.app.push_note(format!(
            "已改参数：推理 {} · 输出上限 {}",
            options.reasoning.name(),
            match options.max_tokens {
                None => "服务端默认".to_string(),
                Some(tokens) => format!("{tokens} token"),
            }
        ));
    }

    /// 鼠标：滚轮一次滚 3 行，左键点击把光标放到点击处。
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

/// 提问监听器：把事件投到界面通道，**在 `on_event` 里等用户作答**。
///
/// 这就是"提问阻塞"的全部：派发方（工具）的 `emit` 同步等待这里返回。
/// 事件总线派发时不持表锁（见 `DefaultEventService::emit`），所以阻塞期间
/// 其他线程的事件派发照常进行。
struct QuestionListener {
    sender: Sender<UiEvent>,
}

impl EventListener for QuestionListener {
    fn on_event(&self, event: &mut dyn BusEvent) {
        let Some(question) = event.as_any_mut().downcast_mut::<QuestionRequested>() else {
            return;
        };

        // 已经有监听器应答过了：先填者生效，别抢
        if question.is_answered() {
            return;
        }

        let (reply, answer) = channel();

        let request = UiEvent::Question {
            source: question.source,
            header: question.header.clone(),
            text: question.text.clone(),
            options: question.options.clone(),
            multi: question.multi,
            reply,
        };

        // 界面已经退出：不填答案，派发方按"没有界面应答"降级，不悬挂
        if self.sender.send(request).is_err() {
            return;
        }

        // 界面把发送端丢了（叠层被丢弃且没回答案）：同样按无应答处理
        let Ok(answer) = answer.recv() else {
            return;
        };

        question.fill(answer);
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
        // 空正文也会送到界面：它负责把"活的流式块"收尾（只发起工具调用的回合没有正文）
        return Some(UiEvent::AssistantText {
            text: assistant.message.content.clone().unwrap_or_default(),
            reasoning: assistant.message.reasoning_content.clone(),
            usage: assistant.usage,
        });
    }

    if let Some(call) = any.downcast_ref::<ToolCallRequested>() {
        return Some(UiEvent::ToolStarted {
            turn: call.turn,
            name: call.call.function.name.clone(),
            arguments: call.call.function.arguments.clone(),
        });
    }

    if let Some(result) = any.downcast_ref::<ToolResult>() {
        return Some(UiEvent::ToolFinished {
            turn: result.turn,
            name: result.name.clone(),
            content: result.content.clone(),
            is_error: result.is_error,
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
