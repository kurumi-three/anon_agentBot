//! 终端生命周期：进入全屏、退出恢复。
//!
//! 进入时显式打开三个能力：raw mode（按键逐字节到达）、bracketed paste（粘贴整段到达，
//! 也是中文进 TUI 的主要途径）、mouse capture（点击定位与滚轮）。
//!
//! 退出必须走两条路：`Drop` 兜正常返回与提前返回，panic hook 兜 panic 展开 ——
//! 只靠 `Drop` 的话，panic 会把终端留在无回显、花屏的状态里。

use std::io::{self, Stdout};
use std::sync::Once;

use crossterm::cursor::{Hide, Show};
use crossterm::event::{
    DisableBracketedPaste, DisableMouseCapture, EnableBracketedPaste, EnableMouseCapture,
};
use crossterm::execute;
use crossterm::terminal::{
    EnterAlternateScreen, LeaveAlternateScreen, disable_raw_mode, enable_raw_mode,
};
use ratatui::backend::CrosstermBackend;
use ratatui::{Frame, Terminal as Inner};

pub struct Terminal {
    inner: Inner<CrosstermBackend<Stdout>>,
    restored: bool,
}

impl Terminal {
    /// 进入全屏。
    ///
    /// `enable_raw_mode` 一旦成功，终端就已经被改动，而此刻 `Self` 还没造出来、`Drop`
    /// 不会跑 —— 所以任一步失败都要在这里自己把终端还回去。
    pub fn enter() -> io::Result<Self> {
        Terminal::enter_inner().inspect_err(|_| Terminal::restore_screen())
    }

    fn enter_inner() -> io::Result<Self> {
        enable_raw_mode()?;

        let mut stdout = io::stdout();
        execute!(
            stdout,
            EnterAlternateScreen,
            Hide,
            EnableBracketedPaste,
            EnableMouseCapture
        )?;

        Ok(Self {
            inner: Inner::new(CrosstermBackend::new(stdout))?,
            restored: false,
        })
    }

    pub fn draw<F>(&mut self, render: F) -> io::Result<()>
    where
        F: FnOnce(&mut Frame),
    {
        self.inner.draw(render).map(|_| ())
    }

    /// 恢复终端（幂等）。
    pub fn restore(&mut self) {
        if self.restored {
            return;
        }

        self.restored = true;
        Terminal::restore_screen();
    }

    /// 不依赖实例的恢复：panic hook 里拿不到 `Terminal`，只能走这条路。
    fn restore_screen() {
        // 退出路径上"尽力恢复"比"精确报错"重要：任一步失败不看其余步骤
        let _ = disable_raw_mode();
        let _ = execute!(
            io::stdout(),
            DisableMouseCapture,
            DisableBracketedPaste,
            LeaveAlternateScreen,
            Show
        );
    }
}

impl Drop for Terminal {
    fn drop(&mut self) {
        self.restore();
    }
}

/// 安装 panic hook：panic 时先恢复终端，再交给原 hook 打印回溯。只装一次。
pub fn install_panic_hook() {
    static ONCE: Once = Once::new();

    ONCE.call_once(|| {
        let previous = std::panic::take_hook();

        std::panic::set_hook(Box::new(move |info| {
            Terminal::restore_screen();
            previous(info);
        }));
    });
}
