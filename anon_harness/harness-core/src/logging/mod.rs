//! 日志系统：宿主自身的诊断信息与插件日志的**唯一出口**。
//!
//! # 边界
//!
//! - 只负责"记日志"，不负责配置文件 —— 配置文件在 [`crate::config`]；
//! - 路径由数据目录布局（`crate::config::files` 的 `HARNESS_LOG`）给出，
//!   写入方式由本模块自己决定；
//! - 审计是独立系统（结构化 JSONL、失败不影响业务），不经过这里；
//! - 本地后端（`llama-server`）的 stdout/stderr 是**子进程输出重定向**，也不是日志记录。
//!
//! # 为什么用 `log` 门面而不是自定 trait
//!
//! `log` 的宏展开成"级别判断 + 调用全局 logger"，开销接近零，且是 Rust 生态的通用门面。
//! **插件不能共用这份 logger**：插件是 cdylib，静态链接后各自有一份 `log` 的全局静态，
//! 在插件里调 `log::info!` 只会写进它自己那份（没人安装，直接丢弃）。所以插件日志走
//! [`PluginContext`](harness_api::plugin::PluginContext) 携带的 [`PluginLogger`]：
//! 宿主实现 [`Logger`](harness_api::plugin::Logger)，经生命周期入参交给插件 ——
//! 那是跨 dylib 唯一能对齐的做法。
//!
//! # 级别与去处
//!
//! - `HARNESS_LOG=off|error|warn|info|debug|trace`（缺省 `info`）；
//! - `HARNESS_TUI_DEBUG=1` 等价于把级别提到 `debug`（TUI 按键诊断用）；
//! - 启动时装控制台 + 文件两个去处；TUI 进入全屏前调 [`mute_console`] 关掉控制台，
//!   否则日志会把画面冲花。

use std::fs::{File, OpenOptions};
use std::io::{self, Write};
use std::path::Path;
use std::sync::Mutex;
use std::sync::RwLock;
use std::time::{SystemTime, UNIX_EPOCH};

use log::{LevelFilter, Log, Metadata, Record};

/// 日志级别环境变量。
pub const LOG_ENV: &str = "HARNESS_LOG";

/// TUI 按键诊断开关：存在即把级别提到 `debug`。
pub const TUI_DEBUG_ENV: &str = "HARNESS_TUI_DEBUG";

/// 一条日志的去处。
enum Sink {
    /// 标准输出：TUI 进入前用。
    Console,
    /// 追加写的文件：TUI 进入后唯一去处。
    File(Mutex<File>),
}

impl Sink {
    /// 写一行；失败静默（日志不该反过来打断业务，也不该在 TUI 里二次破坏画面）。
    fn write(&self, line: &str) {
        match self {
            Self::Console => {
                let mut stdout = io::stdout().lock();
                let _ = writeln!(stdout, "{line}");
            }
            Self::File(file) => {
                let mut file = file.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
                let _ = writeln!(file, "{line}");
                let _ = file.flush();
            }
        }
    }
}

/// 宿主 logger：一份不可变的全局实例，去处可增删。
pub struct HostLog {
    sinks: RwLock<Vec<Sink>>,
}

impl HostLog {
    /// 空实例（还没有任何去处）。
    const fn new() -> Self {
        Self {
            sinks: RwLock::new(Vec::new()),
        }
    }
}

/// 全局 logger：`log::set_logger` 要求 `&'static`。
static LOGGER: HostLog = HostLog::new();

/// 装入 logger 与控制台去处。
///
/// 只初始化一次；重复调用是空操作。级别由环境变量决定，先于配置加载 ——
/// 因为"配置加载本身失败"也需要能记下来。
pub fn init() {
    let level = level_from_env();

    if log::set_logger(&LOGGER).is_err() {
        return;
    }

    log::set_max_level(level);
    LOGGER
        .sinks
        .write()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
        .push(Sink::Console);
}

/// 追加文件去处（父目录按需创建）。
///
/// 日志是独立系统：路径由数据目录布局声明，文件由本模块自己打开与写入。
pub fn attach_file(path: &Path) -> io::Result<()> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)?;
    }

    let file = OpenOptions::new().create(true).append(true).open(path)?;

    LOGGER
        .sinks
        .write()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
        .push(Sink::File(Mutex::new(file)));

    Ok(())
}

/// 关掉控制台去处：进全屏 TUI 之前调用。
pub fn mute_console() {
    LOGGER
        .sinks
        .write()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
        .retain(|sink| !matches!(sink, Sink::Console));
}

/// 恢复控制台去处：终端已经还回去（TUI 退出/失败）时用，避免错误只留在文件里。
pub fn unmute_console() {
    let mut sinks = LOGGER
        .sinks
        .write()
        .unwrap_or_else(|poisoned| poisoned.into_inner());

    if sinks.iter().any(|sink| matches!(sink, Sink::Console)) {
        return;
    }

    sinks.push(Sink::Console);
}

impl Log for HostLog {
    /// 级别过滤由 `log::max_level` 负责；这里只回答"logger 在不在"。
    fn enabled(&self, _metadata: &Metadata<'_>) -> bool {
        true
    }

    fn log(&self, record: &Record<'_>) {
        let line = format!(
            "[{}] [{:<5}] [{}] {}",
            timestamp(),
            record.level(),
            record.target(),
            record.args()
        );

        for sink in self
            .sinks
            .read()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .iter()
        {
            sink.write(&line);
        }
    }

    fn flush(&self) {}
}

/// 当前时间（UTC，`HH:MM:SS`）。诊断只关心顺序与粗粒度时刻，不引时区库。
fn timestamp() -> String {
    let seconds = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|elapsed| elapsed.as_secs())
        .unwrap_or_default()
        % 86_400;

    format!(
        "{:02}:{:02}:{:02}",
        seconds / 3_600,
        seconds % 3_600 / 60,
        seconds % 60
    )
}

/// 环境变量 → 级别；不认识的值按 `info` 处理（不静默关日志）。
fn level_from_env() -> LevelFilter {
    let level = parse_level(std::env::var(LOG_ENV).ok().as_deref().unwrap_or_default());

    // TUI 按键诊断是高频细节：单独一个开关，比逼用户记住 `HARNESS_LOG=debug` 更顺手
    if std::env::var_os(TUI_DEBUG_ENV).is_some() && level < LevelFilter::Debug {
        return LevelFilter::Debug;
    }

    level
}

/// 级别的文本形式。
fn parse_level(text: &str) -> LevelFilter {
    match text.trim().to_ascii_lowercase().as_str() {
        "off" => LevelFilter::Off,
        "error" => LevelFilter::Error,
        "warn" => LevelFilter::Warn,
        "debug" => LevelFilter::Debug,
        "trace" => LevelFilter::Trace,
        _ => LevelFilter::Info,
    }
}

/// 交给插件的日志器实例：把插件日志写进本进程的日志系统。
///
/// 它实现的是契约层的 [`Logger`](harness_api::plugin::Logger)，不是本模块的 sink 机制 ——
/// 插件只看到"写一条日志"，格式与去处由宿主决定。
///
/// 实例由入口（`main.rs`）构造并放进插件上下文 —— 本模块不持有全局上下文。
pub struct PluginLogger;

impl harness_api::plugin::Logger for PluginLogger {
    fn log(&self, level: harness_api::plugin::LogLevel, message: &str) {
        let level = match level {
            harness_api::plugin::LogLevel::Error => log::Level::Error,
            harness_api::plugin::LogLevel::Warn => log::Level::Warn,
            harness_api::plugin::LogLevel::Info => log::Level::Info,
            harness_api::plugin::LogLevel::Debug => log::Level::Debug,
            harness_api::plugin::LogLevel::Trace => log::Level::Trace,
        };

        log::log!(target: "plugin", level, "{message}");
    }
}
