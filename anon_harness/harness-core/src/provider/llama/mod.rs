//! 本地 llama.cpp 后端：GGUF 权重 + llama-server 子进程 + OpenAI 兼容 HTTP。
//!
//! # 两种形态
//!
//! | 模式 | 谁起进程 | 端点 | 生命周期 |
//! | --- | --- | --- | --- |
//! | `managed: false`（默认） | 用户（systemd / 手动 / 别的工具） | 配置里的固定端口 | 只探活，零进程管理 |
//! | `managed: true` | 本模块的 [`server::Server`] | 挑空闲端口后回填 | `prewarm` 异步拉起，宿主退出时 [`shutdown_all`] |
//!
//! 两种形态共用同一个 [`Chat`] 与 [`DIALECT`]，差别只在「端点从哪来」。
//!
//! # 为什么关停是显式的
//!
//! 目录只存 `&'static` 模型，`Box::leak` 之后永不析构 —— `Drop` 不会跑。
//! 所以托管实例登记在 [`INSTANCES`] 里，由宿主退出路径调 [`shutdown_all`] 显式回收；
//! 不这么做，`llama-server` 会变孤儿进程，继续占内存和端口。
//!
//! # 为什么 `prewarm` 是异步的
//!
//! 0.6B 冷启动在 CPU 上要几秒到几十秒。装配期同步等，会让 TUI 黑屏到服务就绪；
//! 异步拉起则界面先起来，`ready()` 在服务就绪前一直返回 `false`。

pub mod dialect;
mod server;

use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde::Deserialize;

use harness_api::context::Message;
use harness_api::model::{Fatal, LlmModel, Model, ModelRef, Reply};
use harness_api::provider::{LoadError, LoadSpec, Provider};

use self::server::{Server, ServerSpec};
use crate::provider::chat::{Chat, ChatOptions, ChatSpec};
use crate::provider::parse_params;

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
    /// 思考模式；缺省关闭（Qwen3 默认开，正文会被 reasoning 吃掉）。
    pub thinking: bool,
    /// 等就绪的上限（秒）；缺省 [`DEFAULT_BOOT_TIMEOUT_SECS`]。
    pub boot_timeout_secs: Option<u64>,
}

/// 托管实例登记表：只登记 `managed: true` 的实例，供宿主退出时统一关停。
static INSTANCES: Mutex<Vec<Arc<Managed>>> = Mutex::new(Vec::new());

/// 关停全部托管服务；宿主退出路径调用它。
///
/// 幂等：没有托管实例、或已经关过，都是空操作。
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

    fn encode(&self, messages: &[Message]) -> Result<String, Fatal> {
        self.chat.encode(messages)
    }

    fn decode(&self, body: &str) -> Result<Reply, String> {
        self.chat.decode(body)
    }

    fn complete(&self, messages: &[Message]) -> Result<Reply, String> {
        self.chat.complete(messages)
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

    /// 启动失败写数据目录：TUI 全屏时不能往标准输出打印。
    fn log_failure(error: &str) {
        let Ok(root) = crate::paths::root() else {
            return;
        };
        let path = crate::paths::file_at(&root, "llama.log");

        if let Ok(mut file) = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&path)
        {
            use std::io::Write;
            let _ = writeln!(file, "llama-server 启动失败：{error}");
        }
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
        let options = ChatOptions {
            thinking: params.thinking,
        };

        if !params.managed {
            return load_external(&params, options);
        }

        load_managed(spec, &params, options)
    }
}

/// 外部常驻：只连端点，不管进程。
fn load_external(params: &LlamaParams, options: ChatOptions) -> Result<ModelRef, LoadError> {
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
    options: ChatOptions,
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

    match std::env::var_os("HOME") {
        Some(home) => PathBuf::from(home).join(rest),
        None => PathBuf::from(path),
    }
}

/// 服务日志目录：数据目录下的 `logs/`，数据目录不可用时退回临时目录。
fn log_dir() -> PathBuf {
    match crate::paths::root() {
        Ok(root) => root.join("logs"),
        Err(_) => std::env::temp_dir().join("harness-logs"),
    }
}

#[cfg(test)]
mod tests {
    use std::fs;
    use std::time::{SystemTime, UNIX_EPOCH};

    use super::*;

    fn temp_dir(tag: &str) -> PathBuf {
        let unique = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("系统时间不该早于 Unix 纪元")
            .as_nanos();
        let path = std::env::temp_dir().join(format!("harness-llama-{tag}-{unique}"));

        fs::create_dir_all(&path).expect("建临时目录");

        path
    }

    fn spec(dir: Option<PathBuf>, params: serde_json::Value) -> LoadSpec {
        LoadSpec {
            dir,
            params: if params.is_null() {
                String::new()
            } else {
                params.to_string()
            },
        }
    }

    #[test]
    fn params_default_to_external_mode_with_thinking_off() {
        let params: LlamaParams =
            parse_params(&spec(None, serde_json::Value::Null)).expect("缺省参数应当可用");

        assert!(!params.managed, "默认不托管：需要用户显式打开");
        assert!(!params.thinking, "思考默认关闭");
        assert_eq!(params.ctx, None);
    }

    #[test]
    fn a_single_gguf_is_picked_automatically() {
        let dir = temp_dir("single");
        let weights = dir.join("model.gguf");
        fs::write(&weights, b"fake").expect("建假权重");

        assert_eq!(
            resolve_weights(&dir, None).expect("应当找到唯一权重"),
            weights
        );
    }

    #[test]
    fn several_gguf_files_require_an_explicit_choice() {
        let dir = temp_dir("several");
        fs::write(dir.join("a.gguf"), b"a").expect("建假权重");
        fs::write(dir.join("b.gguf"), b"b").expect("建假权重");

        let error = resolve_weights(&dir, None).expect_err("多个权重应当要求指定");

        assert!(error.to_string().contains("params.model"), "{error}");
    }

    #[test]
    fn an_explicit_weight_that_does_not_exist_is_reported() {
        let dir = temp_dir("explicit");

        let error = resolve_weights(&dir, Some("nope.gguf")).expect_err("不存在的权重应当报错");

        assert!(error.to_string().contains("找不到权重"), "{error}");
    }

    #[test]
    fn external_mode_needs_no_weights_and_points_at_the_default_endpoint() {
        let loaded = PROVIDER
            .load(&spec(None, serde_json::json!({ "managed": false })))
            .expect("外部模式不该要求目录");

        assert_eq!(loaded.model().name(), "llama");
        assert_eq!(loaded.model().label(), "llama:local");
    }

    #[test]
    fn managed_mode_requires_a_model_directory() {
        let error = PROVIDER
            .load(&spec(None, serde_json::json!({ "managed": true })))
            .expect_err("托管模式需要 dir");

        assert!(matches!(error, LoadError::MissingDir { .. }), "{error}");
    }

    #[test]
    fn shutting_down_with_no_instances_is_a_no_op() {
        // 幂等：宿主退出路径可以无条件调用
        shutdown_all();
    }

    /// 真实后端冒烟：需要本机已有 llama-server。
    ///
    /// 默认连 [`DEFAULT_ENDPOINT`]；用 `HARNESS_LLAMA_SMOKE_ENDPOINT` 指到别的端口。
    /// 标 `ignore` 是因为它依赖环境，不该让常规测试变红。
    #[test]
    #[ignore = "需要本机 llama-server"]
    fn a_real_completion_round_trips() {
        let endpoint = std::env::var("HARNESS_LLAMA_SMOKE_ENDPOINT")
            .unwrap_or_else(|_| DEFAULT_ENDPOINT.to_string());
        let loaded = PROVIDER
            .load(&spec(None, serde_json::json!({ "endpoint": endpoint })))
            .expect("外部模式应当装得出来");
        let ModelRef::Llm(model) = loaded else {
            panic!("llama 应当装出文本模型");
        };

        let reply = model
            .complete(&[harness_api::context::user("只回答两个字：你好")])
            .expect("真实后端应当回复");

        assert!(!reply.text.trim().is_empty(), "回复不该为空：{reply:?}");
    }
}
