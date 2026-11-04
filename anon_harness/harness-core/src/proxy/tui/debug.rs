//! TUI 事件诊断：按键、鼠标、粘贴的逐条记录，用来回答「按键到底有没有到达进程」
//! 这类**环境**问题 —— 看代码看不出来，尤其 IDE 的 Run 窗口完全可能把按键吞掉。
//!
//! 诊断走日志系统（[`crate::logging`]）的 `debug` 级别，不开就不产生任何输出：
//!
//! ```bash
//! HARNESS_TUI_DEBUG=1 cargo run --manifest-path anon_harness/Cargo.toml -p harness-core
//! # 等价于 HARNESS_LOG=debug
//! tail -f ~/.harness/logs/harness.log
//! ```
//!
//! 全屏界面下不能写标准输出（会冲花画面）—— 日志系统进 TUI 前已把控制台去处关掉，
//! 这里只管发一条 `debug` 记录。

/// 记一行诊断；级别不够时宏直接返回，不产生格式化开销。
pub fn log(message: &str) {
    ::log::debug!(target: "tui", "{message}");
}

/// 诊断是否开启（启动横幅用）。
pub fn is_enabled() -> bool {
    ::log::log_enabled!(target: "tui", ::log::Level::Debug)
}

/// 日志文件路径（启动横幅里告诉用户去哪儿看）。
pub fn path_display() -> String {
    match crate::config::files::files()
        .and_then(|files| files.path(&crate::config::files::HARNESS_LOG).ok())
    {
        Some(path) => path.display().to_string(),
        None => "<宿主未安装文件系统>".to_string(),
    }
}
