//! TUI 启动代理：全屏两栏界面（左栏对话记录 + 输入框，右栏信息栏）。
//!
//! 本模块只做代理该做的事 —— 报名字、启动会话、收尾；界面本身在
//! [`session`]（终端与主循环）、[`view`]（画面）、[`app`]（状态）、[`editor`]（输入）、
//! [`overlay`]（弹窗）、[`markdown`]（正文排版）。

mod app;
mod editor;
mod input;
mod markdown;
mod overlay;
mod session;
mod terminal;
mod view;

use std::io::IsTerminal;

use harness_api::proxy::Proxy;

pub struct Tui;

impl Proxy for Tui {
    fn name(&self) -> &'static str {
        "tui"
    }

    fn start(&self) {
        terminal::install_panic_hook();
        Tui::warn_about_environment();

        let result = session::Session::open()
            .and_then(|mut session| session.run().map_err(|error| error.to_string()));

        // 终端由 `Terminal` 的 Drop 与 panic hook 兜住恢复；控制台的日志去处要在这里恢复
        crate::logging::unmute_console();

        if let Err(error) = result {
            log::error!(target: "tui", "退出：{error}");
        }
    }
}

impl Tui {
    /// 进入全屏前提示一类"看着像 bug"的环境问题。
    fn warn_about_environment() {
        if std::io::stdin().is_terminal() {
            return;
        }

        log::warn!(
            target: "tui",
            "标准输入不是终端。若按键无反应，请改用系统终端运行\
             （IDE 的 Run 窗口需要开启 \"Emulate terminal in output console\"）。"
        );
    }
}
