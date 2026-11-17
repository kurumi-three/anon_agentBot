//! 本地模型的异步加载槽位。
//!
//! 本地权重是 GB 级：`Provider::load` 在装配期同步跑，不能在这里等权重读完，
//! 否则启动会卡十几秒到几十秒。所以装载只做两件事 —— 校验目录、返回空壳；
//! 真正读权重在 [`Slot::spawn`]（由 `Model::prewarm` 触发）的后台线程里。
//!
//! 状态语义与 `llama` 托管后端一致：`ready()` 表达「配置就绪、没被证伪」，
//! 加载失败才算不可用 —— 真正的可用性由推理方法兜底（未就绪返回 `None` / 错误）。

use std::sync::{Arc, Mutex};

/// 槽位状态。
enum Loaded<T> {
    /// 还没开始加载（`Provider::load` 刚返回）。
    Pending,
    /// 后台线程正在读权重。
    Loading,
    /// 加载完成，可以推理。
    Ready(Arc<T>),
    /// 加载失败，带原因。
    Failed(String),
}

/// 一次加载、多次取用的模型槽位。
///
/// 模型对象本身是 `&'static`（目录只存引用），所以槽位不负责释放；
/// 它只负责"权重有没有进来"这一个问题。
pub struct Slot<T> {
    /// 用 `Arc` 是为了把句柄 clone 进后台线程 —— `spawn` 拿的是 `&self`，
    /// 而模型对象本身是 `'static`，不能依赖调用方持有所有权。
    state: Arc<Mutex<Loaded<T>>>,
}

impl<T: Send + Sync + 'static> Slot<T> {
    /// 空槽位。
    pub fn new() -> Self {
        Self {
            state: Arc::new(Mutex::new(Loaded::Pending)),
        }
    }

    /// 是否可用。
    ///
    /// `Pending` / `Loading` 都返回 `true`：装配期问"这份配置能不能用"时，
    /// 还没有证据说它不行；`Failed` 才是唯一否证。
    pub fn ready(&self) -> bool {
        !matches!(*self.state.lock().unwrap(), Loaded::Failed(_))
    }

    /// 已加载的实例；加载中或失败时返回 `None`。
    pub fn get(&self) -> Option<Arc<T>> {
        match &*self.state.lock().unwrap() {
            Loaded::Ready(inner) => Some(Arc::clone(inner)),
            _ => None,
        }
    }

    /// 后台加载；幂等（已开始加载或已有实例时什么都不做）。
    ///
    /// 失败只写日志与状态，不 panic、不重试：本地权重缺失是配置问题，
    /// 重试只会把同一个错误刷屏。`target` 用 `local`，日志去处在宿主。
    pub fn spawn(
        &self,
        kind: &'static str,
        build: impl FnOnce() -> Result<T, String> + Send + 'static,
    ) {
        {
            let mut state = self.state.lock().unwrap();

            // 只从 Pending 出发：Loading / Ready 说明已经有人在干，Failed 说明不必再试
            if !matches!(*state, Loaded::Pending) {
                return;
            }

            *state = Loaded::Loading;
        }

        let slot = Arc::clone(&self.state);
        let spawned = std::thread::Builder::new()
            .name(format!("harness-local-{kind}"))
            .spawn(move || {
                let started = std::time::Instant::now();
                let outcome = std::panic::catch_unwind(std::panic::AssertUnwindSafe(build))
                    .unwrap_or_else(|payload| {
                        Err(format!("加载线程 panic：{}", panic_message(&payload)))
                    });

                match outcome {
                    Ok(instance) => {
                        *slot.lock().unwrap() = Loaded::Ready(Arc::new(instance));
                        log::info!(
                            target: "local",
                            "{kind} 加载完成（{:.0} ms）",
                            started.elapsed().as_secs_f64() * 1000.0,
                        );
                    }
                    Err(error) => {
                        log::error!(target: "local", "{kind} 加载失败：{error}");
                        *slot.lock().unwrap() = Loaded::Failed(error);
                    }
                }
            });

        // 线程起不来（名字非法、系统资源不足）也要落到终态，否则会永远停在 Loading
        if let Err(error) = spawned {
            log::error!(target: "local", "{kind} 加载线程起不来：{error}");
            *self.state.lock().unwrap() = Loaded::Failed(error.to_string());
        }
    }

    /// 状态描述（`Model::label` 与启动日志用）。
    pub fn status(&self) -> &'static str {
        match &*self.state.lock().unwrap() {
            Loaded::Pending => "未预热",
            Loaded::Loading => "加载中",
            Loaded::Ready(_) => "就绪",
            Loaded::Failed(_) => "加载失败",
        }
    }

    /// 失败原因（`Model::label` 用，让人知道该去查哪个文件）。
    pub fn error(&self) -> Option<String> {
        match &*self.state.lock().unwrap() {
            Loaded::Failed(error) => Some(error.clone()),
            _ => None,
        }
    }
}

impl<T: Send + Sync + 'static> Default for Slot<T> {
    fn default() -> Self {
        Self::new()
    }
}

/// panic 载荷 → 一句话（`catch_unwind` 拿到的是 `Box<dyn Any>`）。
fn panic_message(payload: &Box<dyn std::any::Any + Send>) -> String {
    if let Some(text) = payload.downcast_ref::<&'static str>() {
        return (*text).to_string();
    }

    if let Some(text) = payload.downcast_ref::<String>() {
        return text.clone();
    }

    "未知原因".to_string()
}
