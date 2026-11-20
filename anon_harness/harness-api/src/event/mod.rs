//! 事件模块：agent 关键点的**分发与拦截**。
//!
//! 事件服务本身就是一个服务（身份 `harness:event`，宿主内置），但监听器按标识**累积**，
//! 与服务表「后注册者接替」刻意相反：服务是唯一的，监听器是多个的。
//!
//! 标识由类型全路径派生（[`EventId::of`]），跨 dylib 稳定。加一个事件 = 加一个类型 +
//! 实现 [`Event`]（可取消的再实现 [`Cancellable`]），总线不用改，样板走 [`impl_event!`](crate::impl_event)。
//!
//! 边界：不带历史（不落盘、不重放）、不管后果（取消只是标状态，后果由触发方负责）、
//! 不是数据流（流式增量走 channel）。
//!
//! 事件有三类语义，都在上面这条边界内：
//!
//! - **观察型**：内容已经产生，监听器只能看（消息事件、轮步边界事件）；
//! - **门禁型**：可取消，取消只是标记（`TurnStart` / `StepStart` / `ToolCallRequested`）；
//! - **应答型**：监听器把答案**回填**到事件上（[`agent::QuestionRequested`]），派发方在
//!   `emit` 返回后读取。答只对本次派发有效、先填者生效；没有监听器就等于没有交互，由
//!   派发方按降级处理 —— 这一类不需要额外的默认实现。

pub mod agent;

use std::any::Any;

use crate::NamespacedKey;
use crate::priority::Priority;
use crate::service::ServiceInterface;

/// 事件标识。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct EventId(&'static str);

impl EventId {
    /// 直接给出标识。常规路径是从类型派生（[`EventId::of`]），
    /// 这个入口留给「标识要与类型名不同」的少数场景。
    pub const fn new(id: &'static str) -> Self {
        Self(id)
    }

    /// 由类型全路径派生 —— 泛型注册与实例方法走的是同一条来源，因此必然一致。
    pub fn of<T: ?Sized>() -> Self {
        Self(std::any::type_name::<T>())
    }

    /// 标识原文。
    pub const fn as_str(self) -> &'static str {
        self.0
    }
}

impl std::fmt::Display for EventId {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(formatter, "{}", self.0)
    }
}

/// 事件来源：内置事件由宿主产出，自定义事件由插件产出。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EventOrigin {
    /// 宿主内置事件。
    Builtin,
    /// 插件自定义事件。
    Plugin,
}

/// 取消位：可取消的事件**内嵌**它，由 [`Cancellable`] 暴露给强类型代码，
/// 由 [`Event::cancel_slot`] 暴露给 trait object 一侧 —— 两边操作的是同一个位。
#[derive(Debug, Default, Clone, PartialEq, Eq)]
pub struct Cancelled {
    reason: Option<String>,
}

impl Cancelled {
    /// 置位并记下原因；重复取消以最后一次为准。
    pub fn cancel(&mut self, reason: impl Into<String>) {
        self.reason = Some(reason.into());
    }

    /// 是否已被取消。
    pub fn is_cancelled(&self) -> bool {
        self.reason.is_some()
    }

    /// 取消原因。
    pub fn reason(&self) -> Option<&str> {
        self.reason.as_deref()
    }
}

/// 所有事件的基础 trait；除 [`Event::as_any_mut`] 外都有默认实现。
pub trait Event: 'static {
    /// 事件标识：默认由类型全路径派生。
    fn id(&self) -> EventId {
        EventId::of::<Self>()
    }

    /// 事件来源：默认内置。
    fn origin(&self) -> EventOrigin {
        EventOrigin::Builtin
    }

    /// 取消位：可取消事件覆写成 `Some(&mut self.cancelled)`。
    /// trait object 一侧拿不到具体类型，取消必须能在不知道类型时完成。
    fn cancel_slot(&mut self) -> Option<&mut Cancelled> {
        None
    }

    /// 向下转换入口；`TypeId` 只在单个编译产物内唯一，插件一侧不要依赖它。
    fn as_any_mut(&mut self) -> &mut dyn Any;
}

pub trait Cancellable: Event {
    /// 只读取消位。
    fn cancelled(&self) -> &Cancelled;
    /// 可写取消位。
    fn cancelled_mut(&mut self) -> &mut Cancelled;

    /// 置位并记下原因。
    fn cancel(&mut self, reason: impl Into<String>) {
        self.cancelled_mut().cancel(reason);
    }

    /// 是否已被取消。
    fn is_cancelled(&self) -> bool {
        self.cancelled().is_cancelled()
    }

    /// 取消原因。
    fn cancel_reason(&self) -> Option<&str> {
        self.cancelled().reason()
    }
}

pub trait EventListener: Send + Sync + 'static {
    /// 处理一次事件；想拦下就通过 [`Event::cancel_slot`] 置位。
    fn on_event(&self, event: &mut dyn Event);
}

impl<F: Fn(&mut dyn Event) + Send + Sync + 'static> EventListener for F {
    fn on_event(&self, event: &mut dyn Event) {
        self(event);
    }
}

/// 一次派发的结果。
#[derive(Debug, Default, Clone, Copy, PartialEq, Eq)]
pub struct EmitReport {
    /// 本次派发调用的监听器数量。
    pub listeners: usize,
    /// 派发结束时事件是否处于已取消状态。
    pub cancelled: bool,
}

/// 事件服务。
///
/// 要求 `Send + Sync`：事件会从多个线程发出（对话线程发、界面线程收），
/// 服务句柄本身也要能跨线程传递。
pub trait EventService: Send + Sync {
    /// 挂一个监听器；返回 `false` 表示这个实现拒绝注册。
    ///
    /// `priority` 是**派发顺序**（升序，同值按注册先后），不是接替权 —— 与服务表相反。
    /// 监听器是累积的，同一标识上可以多个。派发期间监听器内可以安全地再调本服务。
    fn register(
        &self,
        id: EventId,
        priority: Priority,
        listener: &'static dyn EventListener,
    ) -> bool;

    /// 注销监听器（按身份匹配），返回被移除的数量。
    fn unregister(&self, id: EventId, listener: &'static dyn EventListener) -> usize;

    /// 派发事件；返回本次派发的统计。
    fn emit(&self, event: &mut dyn Event) -> EmitReport;
}

impl ServiceInterface for dyn EventService + 'static {
    const NAME: NamespacedKey = NamespacedKey::new("harness", "event");
}

/// 为一个事件类型生成 [`Event`]（可取消时再生成 [`Cancellable`]）实现。
///
/// ```text
/// pub struct MyEvent {
///     pub payload: String,
///     cancelled: Cancelled,      // 可取消事件的字段名固定为 cancelled
/// }
///
/// harness_api::impl_event!(MyEvent, cancellable);
/// ```
#[macro_export]
macro_rules! impl_event {
    ($ty:ty) => {
        impl $crate::event::Event for $ty {
            fn as_any_mut(&mut self) -> &mut dyn ::core::any::Any {
                self
            }
        }
    };
    ($ty:ty, cancellable) => {
        impl $crate::event::Event for $ty {
            fn as_any_mut(&mut self) -> &mut dyn ::core::any::Any {
                self
            }

            fn cancel_slot(&mut self) -> ::core::option::Option<&mut $crate::event::Cancelled> {
                ::core::option::Option::Some(&mut self.cancelled)
            }
        }

        impl $crate::event::Cancellable for $ty {
            fn cancelled(&self) -> &$crate::event::Cancelled {
                &self.cancelled
            }

            fn cancelled_mut(&mut self) -> &mut $crate::event::Cancelled {
                &mut self.cancelled
            }
        }
    };
}
