//! 本地 llama.cpp 后端：GGUF 权重 + llama-server 子进程 + OpenAI 兼容 HTTP。
//!
//! 两种形态共用同一个 [`Chat`] 与 [`DIALECT`]，差别只在端点从哪来：
//! `managed: false`（默认）连用户起的固定端口，只探活；`managed: true` 由本模块挑空闲端口
//! 拉起子进程，`prewarm` 异步回填端点（0.6B 冷启动要数秒，同步等会让 TUI 黑屏）。
//!
//! 关停必须显式：目录只存 `&'static` 模型，`Box::leak` 之后永不析构，
//! 所以托管实例登记在 [`INSTANCES`] 里，由宿主退出路径调 [`shutdown_all`] 回收。

pub mod dialect;
mod server;

use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde::Deserialize;

use harness_api::context::Message;
use harness_api::model::{Delta, Fatal, LlmModel, Model, ModelRef, Reply};
use harness_api::provider::{LoadError, LoadSpec, Provider};
use harness_api::tool::Tool;

use self::server::{Server, ServerSpec};
use crate::provider::parse_params;
use harness_api::chat::{Chat, ChatSpec, ImageBudget};
use harness_api::model::{ModelOptions, Reasoning};

pub use self::dialect::DIALECT;

/// 本地推理的一次请求时限：0.6B 在 CPU 上吐 500 token 也要几十秒，按远端 120 s 会误杀。
pub const LOCAL_TIMEOUT: Duration = Duration::from_secs(600);
/// 外部常驻模式没写 endpoint 时的默认地址。
pub const DEFAULT_ENDPOINT: &str = "http://127.0.0.1:8080";
/// 默认上下文长度（模型自带 40960，但对 0.6B 无意义，长文质量会塌）。
pub const DEFAULT_CTX: u32 = 8192;
/// 默认启动等待上限（秒）。
pub const DEFAULT_BOOT_TIMEOUT_SECS: u64 = 180;

/// 配置里 `params` 段的类型（由本提供商解释）。
#[derive(Debug, Clone, Default, Deserialize)]
#[serde(rename_all = "camelCase", default)]
pub struct LlamaParams {
    /// GGUF 文件名（相对 `dir`）或绝对路径；缺省时在 `dir` 里找唯一一个 `.gguf`。
    pub model: Option<String>,
    /// 外部常驻模式的端点；`managed: true` 时忽略（由运行期回填）。
    pub endpoint: Option<String>,
    /// 是否由 harness 拉起子进程。
    pub managed: bool,
    /// 上下文长度；缺省 [`DEFAULT_CTX`]。
    pub ctx: Option<u32>,
    /// 线程数；缺省按 CPU 自动。
    pub threads: Option<u32>,
    /// 卸载到 GPU 的层数；缺省 0（纯 CPU）。
    pub gpu_layers: Option<u32>,
    /// `llama-server` 可执行文件；缺省依次找 `~/.local/bin/llama-server` 与 PATH。
    pub server_bin: Option<String>,
    /// 推理档位；`off` 关掉思考模板（Qwen3 默认开，正文会被 reasoning 吃掉）。
    ///
    /// llama.cpp 只分开关，没有强度：`low` / `high` / `max` 在这里等价。
    pub reasoning: Option<Reasoning>,
    /// 输出上限（token）；缺省交给服务端。
    pub max_tokens: Option<u32>,
    /// 等就绪的上限（秒）；缺省 [`DEFAULT_BOOT_TIMEOUT_SECS`]。
    pub boot_timeout_secs: Option<u64>,
}

/// 托管实例登记表：只登记 `managed: true` 的实例，供宿主退出时统一关停。
static INSTANCES: Mutex<Vec<Arc<Managed>>> = Mutex::new(Vec::new());

/// 关停全部托管服务；宿主退出路径调用它。
///
/// 幂等：没有托管实例、或已经关过，都是空操作。
/// 关停全部托管实例（宿主退出路径调用）。
pub fn shutdown_all() {
    let instances = INSTANCES.lock().unwrap().clone();

    for instance in instances {
        instance.shutdown();
    }
}

/// 本地文本后端：一个 [`Chat`] + 可选的托管服务。
pub struct Llama {
    chat: Arc<Chat>,
    managed: Option<Arc<Managed>>,
}

impl Llama {
    /// 托管实例的启动错误（没有错误或非托管模式时为 `None`）。
    pub fn last_error(&self) -> Option<String> {
        let managed = self.managed.as_ref()?;

        managed.state.lock().unwrap().error.clone()
    }
}

impl Model for Llama {
    fn name(&self) -> &'static str {
        "llama"
    }

    /// 就绪判定。
    ///
    /// 托管模式在服务启动前端点未定，这里的 `true` 表示**配置就绪、没有被证伪** ——
    /// 装配器用它判断"配置声明与实际不符"，而托管服务的失败是**异步**的，
    /// 装配期无法得知。真正的可用性由三处兜底：
    ///
    /// 1. [`Llama::label`] 在启动中 / 启动失败时明确标出来；
    /// 2. `complete` 在端点未定时返回"尚未就绪"；
    /// 3. 启动失败会写数据目录下的 `llama.log`。
    fn ready(&self) -> bool {
        let Some(managed) = self.managed.as_ref() else {
            return self.chat.ready();
        };

        if self.chat.endpoint().is_none() {
            return managed.state.lock().unwrap().error.is_none();
        }

        self.chat.ready()
    }

    /// 预热：外部模式只刷新探活；托管模式异步拉起服务。
    ///
    /// 异步是刻意的：冷启动要几秒到几十秒，不能卡住装配与界面启动。
    fn prewarm(&self) {
        self.chat.prewarm();

        let Some(managed) = self.managed.as_ref() else {
            return;
        };

        managed.start(Arc::clone(&self.chat));
    }

    fn label(&self) -> String {
        let Some(managed) = self.managed.as_ref() else {
            return self.chat.label();
        };

        let state = managed.state.lock().unwrap();
        let base = self.chat.label();

        if state.error.is_some() {
            return format!("{base}（启动失败，见 llama.log）");
        }

        if self.chat.endpoint().is_none() {
            return format!("{base}（启动中）");
        }

        base
    }
}

impl LlmModel for Llama {
    fn is_live(&self) -> bool {
        true
    }

    fn encode(&self, messages: &[Message], tools: &[&'static dyn Tool]) -> Result<String, Fatal> {
        self.chat.encode(messages, tools)
    }

    fn decode(&self, body: &str) -> Result<Reply, String> {
        self.chat.decode(body)
    }

    fn complete(&self, messages: &[Message], tools: &[&'static dyn Tool]) -> Result<Reply, String> {
        self.chat.complete(messages, tools)
    }

    fn stream(
        &self,
        messages: &[Message],
        tools: &[&'static dyn Tool],
        on_delta: &mut dyn FnMut(Delta),
    ) -> Result<Reply, String> {
        self.chat.stream(messages, tools, on_delta)
    }
}

/// 托管的 llama-server 与其状态。
struct Managed {
    server_spec: ServerSpec,
    state: Mutex<ManagedState>,
}

/// 托管状态机：`starting` 防止重复拉起，`server` 持有子进程，`error` 留给诊断。
///
/// `stopped` 处理退出竞态：宿主在服务**启动途中**退出时，`shutdown` 还拿不到 `server`；
/// 启动线程完成时必须看到这个标志并立刻关掉刚拉起的进程，否则会留下孤儿。
#[derive(Default)]
struct ManagedState {
    server: Option<Server>,
    starting: bool,
    stopped: bool,
    error: Option<String>,
}

impl Managed {
    /// 异步拉起；已在运行、正在启动或已经关停时是空操作。
    fn start(self: &Arc<Self>, chat: Arc<Chat>) {
        {
            let mut state = self.state.lock().unwrap();

            if state.stopped || state.server.is_some() || state.starting {
                return;
            }

            state.starting = true;
        }

        let managed = Arc::clone(self);
        std::thread::spawn(move || managed.run(chat));
    }

    /// 后台线程体：起服务 → 回填端点 → 记录状态。
    fn run(self: Arc<Self>, chat: Arc<Chat>) {
        match Server::start(&self.server_spec) {
            Ok(server) => {
                chat.set_endpoint(server.base_url().to_string());
                chat.prewarm();

                let mut state = self.state.lock().unwrap();
                state.starting = false;

                // 启动期间宿主已经退出：立刻关掉，不把进程留在后台
                if state.stopped {
                    drop(state);
                    server.shutdown();
                    return;
                }

                state.server = Some(server);
            }
            Err(error) => {
                Self::log_failure(&error);

                let mut state = self.state.lock().unwrap();
                state.error = Some(error);
                state.starting = false;
            }
        }
    }

    /// 关停（幂等）；启动途中的实例由 [`Managed::run`] 自己回收。
    fn shutdown(&self) {
        let server = {
            let mut state = self.state.lock().unwrap();
            state.stopped = true;
            state.server.take()
        };

        if let Some(server) = server {
            server.shutdown();
        }
    }

    /// 启动失败记一条错误：TUI 全屏时日志只落文件，不会冲花画面。
    fn log_failure(error: &str) {
        log::error!(target: "provider", "llama-server 启动失败：{error}");
    }
}

/// 本地 llama.cpp 的提供商。
pub struct LlamaProvider;

/// 注册进提供商表的静态实例。
pub static PROVIDER: LlamaProvider = LlamaProvider;

impl Provider for LlamaProvider {
    fn kind(&self) -> &'static str {
        "llama"
    }

    fn load(&self, spec: &LoadSpec) -> Result<ModelRef, LoadError> {
        let params: LlamaParams = parse_params(spec)?;
        let options = ModelOptions {
            reasoning: params.reasoning.unwrap_or_default(),
            max_tokens: params.max_tokens,
        };

        if !params.managed {
            return load_external(&params, options);
        }

        load_managed(spec, &params, options)
    }
}

/// 外部常驻：只连端点，不管进程。
fn load_external(params: &LlamaParams, options: ModelOptions) -> Result<ModelRef, LoadError> {
    let chat = Chat::new(ChatSpec {
        kind: "llama",
        dialect: &DIALECT,
        endpoint: params
            .endpoint
            .clone()
            .unwrap_or_else(|| DEFAULT_ENDPOINT.to_string()),
        api_key: String::new(),
        model: params.model.clone().unwrap_or_else(|| "local".to_string()),
        options,
        timeout: LOCAL_TIMEOUT,
        supports_images: false,
        image_budget: ImageBudget::default(),
    });
    let llama = Llama {
        chat: Arc::new(chat),
        managed: None,
    };

    Ok(ModelRef::Llm(Box::leak(Box::new(llama))))
}

/// 托管：解析权重与二进制，登记实例，端点由 `prewarm` 回填。
fn load_managed(
    spec: &LoadSpec,
    params: &LlamaParams,
    options: ModelOptions,
) -> Result<ModelRef, LoadError> {
    let dir = spec.required_dir("llama")?;
    let weights = resolve_weights(dir, params.model.as_deref())?;
    let model = weights
        .file_name()
        .and_then(|name| name.to_str())
        .unwrap_or("gguf")
        .to_string();

    let server_spec = ServerSpec {
        binary: resolve_binary(params.server_bin.as_deref())?,
        weights,
        ctx: params.ctx.unwrap_or(DEFAULT_CTX),
        threads: params.threads.unwrap_or(0),
        gpu_layers: params.gpu_layers.unwrap_or(0),
        boot_timeout: Duration::from_secs(
            params
                .boot_timeout_secs
                .unwrap_or(DEFAULT_BOOT_TIMEOUT_SECS),
        ),
        log_dir: log_dir(),
    };

    let chat = Chat::new(ChatSpec {
        kind: "llama",
        dialect: &DIALECT,
        // 端点由服务就绪后回填：此处必须为空
        endpoint: String::new(),
        api_key: String::new(),
        model,
        options,
        timeout: LOCAL_TIMEOUT,
        supports_images: false,
        image_budget: ImageBudget::default(),
    });

    let managed = Arc::new(Managed {
        server_spec,
        state: Mutex::new(ManagedState::default()),
    });
    INSTANCES.lock().unwrap().push(Arc::clone(&managed));

    let llama = Llama {
        chat: Arc::new(chat),
        managed: Some(managed),
    };

    Ok(ModelRef::Llm(Box::leak(Box::new(llama))))
}

/// 权重路径：显式给了就用它（相对 `dir` 解析），没给就在目录里找唯一一个 `.gguf`。
fn resolve_weights(dir: &Path, model: Option<&str>) -> Result<PathBuf, LoadError> {
    let Some(model) = model.map(str::trim).filter(|value| !value.is_empty()) else {
        return find_single_gguf(dir);
    };

    let candidate = Path::new(model);
    let path = if candidate.is_absolute() {
        candidate.to_path_buf()
    } else {
        dir.join(candidate)
    };

    if !path.is_file() {
        return Err(LoadError::Backend {
            kind: "llama".to_string(),
            reason: format!("找不到权重：{}", path.display()),
        });
    }

    Ok(path)
}

/// 在目录里找唯一一个 `.gguf`。
///
/// 多个时报错而不是随便挑一个：静默选中错的权重，会让人拿另一个模型的输出排查半天。
fn find_single_gguf(dir: &Path) -> Result<PathBuf, LoadError> {
    let entries = std::fs::read_dir(dir).map_err(|error| LoadError::Backend {
        kind: "llama".to_string(),
        reason: format!("读不了模型目录（{}）：{error}", dir.display()),
    })?;

    let mut found: Vec<PathBuf> = entries
        .flatten()
        .map(|entry| entry.path())
        .filter(|path| {
            path.extension()
                .is_some_and(|extension| extension.eq_ignore_ascii_case("gguf"))
        })
        .collect();

    match found.len() {
        0 => Err(LoadError::Backend {
            kind: "llama".to_string(),
            reason: format!("模型目录里没有 .gguf 文件：{}", dir.display()),
        }),
        1 => Ok(found.remove(0)),
        count => Err(LoadError::Backend {
            kind: "llama".to_string(),
            reason: format!(
                "模型目录里有 {count} 个 .gguf，请在 params.model 里指定一个（{}）",
                dir.display()
            ),
        }),
    }
}

/// 可执行文件：显式配置 → `~/.local/bin/llama-server` → PATH 里的名字。
fn resolve_binary(given: Option<&str>) -> Result<PathBuf, LoadError> {
    if let Some(given) = given.map(str::trim).filter(|value| !value.is_empty()) {
        let path = expand_tilde(given);

        if !path.is_file() {
            return Err(LoadError::Backend {
                kind: "llama".to_string(),
                reason: format!("找不到 llama-server：{}", path.display()),
            });
        }

        return Ok(path);
    }

    if let Some(home) = std::env::var_os("HOME") {
        let path = PathBuf::from(home).join(".local/bin/llama-server");

        if path.is_file() {
            return Ok(path);
        }
    }

    // 交给 PATH 解析；真的不存在时 spawn 会给出可读错误
    Ok(PathBuf::from("llama-server"))
}

/// 展开开头的 `~`（不引 dirs crate，够用即可）。
fn expand_tilde(path: &str) -> PathBuf {
    let Some(rest) = path.strip_prefix("~/") else {
        return PathBuf::from(path);
    };

    match crate::config::files::home_dir() {
        Some(home) => home.join(rest),
        None => PathBuf::from(path),
    }
}

/// 服务日志目录：数据目录的 `logs/`；宿主没装文件系统时退回临时目录。
fn log_dir() -> PathBuf {
    crate::config::files::files()
        .and_then(|files| files.path(&crate::config::files::LOGS).ok())
        .unwrap_or_else(|| std::env::temp_dir().join("harness-logs"))
}
