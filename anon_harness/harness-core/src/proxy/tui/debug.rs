//! 事件诊断日志：只在 `HARNESS_TUI_DEBUG` 打开时写入，用来回答
//! 「按键到底有没有到达进程」这类**环境**问题 —— 这类问题看代码看不出来：
//! 终端（尤其 IDE 的 Run 窗口）完全可能把按键吞掉，表现为"界面正常但打字没反应"。
//!
//! 用法：
//!
//! ```bash
//! HARNESS_TUI_DEBUG=1 cargo run --manifest-path anon_harness/Cargo.toml -p harness-core
//! # 在 TUI 里敲几个键、粘贴一段中文、滚一下滚轮，然后 Ctrl+C 退出
//! tail -30 ~/.harness/tui-events.log
//! ```
//!
//! 日志走在 `~/.harness/tui-events.log`（与数据目录同处），**不写 stdout/stderr** ——
//! 全屏界面下往标准输出打印会把画面冲花。

use std::fs::{File, OpenOptions};
use std::io::Write;
use std::path::PathBuf;
use std::sync::{Mutex, OnceLock};

use std::time::{SystemTime, UNIX_EPOCH};

/// 日志文件名（放在数据目录下）。
const LOG_FILE: &str = "tui-events.log";

/// 只在环境变量存在时开启：默认零开销、也不给用户留垃圾文件。
fn enabled() -> bool {
    std::env::var_os("HARNESS_TUI_DEBUG").is_some()
}

/// 日志文件句柄：首次写入时打开，进程生命周期内复用。
fn file() -> Option<&'static Mutex<File>> {
    static FILE: OnceLock<Option<Mutex<File>>> = OnceLock::new();

    FILE.get_or_init(|| {
        let path = log_path()?;
        let file = OpenOptions::new()
            .create(true)
            .append(true)
            .open(path)
            .ok()?;

        Some(Mutex::new(file))
    })
    .as_ref()
}

/// 日志路径：数据目录不可用时放弃诊断，不影响界面。
fn log_path() -> Option<PathBuf> {
    let root = crate::paths::root().ok()?;

    Some(crate::paths::file_at(&root, LOG_FILE))
}

/// 记一行事件日志（未开启时什么都不做）。
pub fn log(message: &str) {
    if !enabled() {
        return;
    }

    let Some(file) = file() else {
        return;
    };

    let Ok(mut file) = file.lock() else {
        return;
    };

    // 时间戳用秒：诊断只关心"有没有到""什么顺序"，不需要毫秒精度
    let seconds = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|elapsed| elapsed.as_secs())
        .unwrap_or_default();

    let _ = writeln!(file, "[{seconds}] {message}");
    let _ = file.flush();
}

/// 诊断是否开启（启动时打一行横幅用）。
pub fn is_enabled() -> bool {
    enabled()
}

/// 日志文件路径（启动横幅里告诉用户去哪儿看）。
pub fn path_display() -> String {
    match log_path() {
        Some(path) => path.display().to_string(),
        None => "<数据目录不可用>".to_string(),
    }
}
