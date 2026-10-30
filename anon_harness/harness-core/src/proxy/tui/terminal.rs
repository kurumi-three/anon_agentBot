//! 终端生命周期：进入全屏（alternate screen + raw mode + 粘贴 + 鼠标），
//! 并在**所有**退出路径恢复。
//!
//! 为什么 `Drop` 与 panic hook 都要有：raw mode 下光标隐藏、主屏被切走，
//! 一旦 panic 直接把终端留在花屏状态。`Drop` 兜得住正常返回与 `?` 提前返回，
//! 兜不住 panic 展开 —— 两者缺一不可（见 `docs/harness-agent-loop.md` 6.3）。
//!
//! # 三个终端能力都要显式开
//!
//! - **raw mode**：按键逐字节送达，不被行缓冲扣住（Ctrl+C 也因此不再是 SIGINT）；
//! - **bracketed paste**：粘贴的内容作为**一个 `Event::Paste`** 到达，而不是裸字节流 ——
//!   终端不支持输入法直送中文（GNOME Terminal / Konsole 都是如此），粘贴是中文进 TUI 的
//!   主要途径，不开这个就只能逐字符猜；
//! - **mouse capture**：点击定位光标、滚轮滚动。代价是终端原生拖拽选择失效
//!   （多数终端仍可用 `Shift` + 拖拽绕过）。

use std::io::{self, Stdout};

use crossterm::cursor::{Hide, Show};
use crossterm::event::{
    DisableBracketedPaste, DisableMouseCapture, EnableBracketedPaste, EnableMouseCapture,
};
use crossterm::execute;
use crossterm::terminal::{
    EnterAlternateScreen, LeaveAlternateScreen, disable_raw_mode, enable_raw_mode,
};
use ratatui::backend::CrosstermBackend;
use ratatui::{Frame, Terminal as RatatuiTerminal};

pub struct Terminal {
    inner: RatatuiTerminal<CrosstermBackend<Stdout>>,
    restored: bool,
}

impl Terminal {
    /// 进入全屏界面。
    ///
    /// **失败时也恢复终端**：`enable_raw_mode()` 一旦成功，终端就已经被改动了，
    /// 而此刻 `Self` 还没构造出来、`Drop` 不会跑 —— 不在这里恢复，
    /// 用户就会停在一个无回显、Ctrl+C 不再是 SIGINT 的 shell 里。
    pub fn enter() -> io::Result<Self> {
        match Terminal::enter_inner() {
            Ok(terminal) => Ok(terminal),
            Err(error) => {
                Terminal::restore_screen();
                Err(error)
            }
        }
    }

    /// 真正做进入动作的那一段：任一步失败就冒泡，恢复由 [`Terminal::enter`] 统一负责。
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

        let inner = RatatuiTerminal::new(CrosstermBackend::new(stdout))?;

        Ok(Self {
            inner,
            restored: false,
        })
    }

    pub fn draw<F>(&mut self, render: F) -> io::Result<()>
    where
        F: FnOnce(&mut Frame),
    {
        self.inner.draw(render)?;
        Ok(())
    }

    /// 恢复终端（幂等）：退出备用屏、关粘贴与鼠标、关 raw mode、把光标放回来。
    pub fn restore(&mut self) {
        if self.restored {
            return;
        }

        self.restored = true;
        Terminal::restore_screen();
    }

    /// 不依赖实例的恢复动作：panic hook 里拿不到 `Terminal`，只能走这条路。
    fn restore_screen() {
        // 任一步失败都不影响其余步骤：退出路径上"尽力恢复"比"精确报错"更重要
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

/// 安装 panic hook：panic 时先恢复终端，再交给原来的 hook 打印回溯。
///
/// 只装一次：反复包装会把 hook 链越拉越长。
pub fn install_panic_hook() {
    static ONCE: std::sync::Once = std::sync::Once::new();

    ONCE.call_once(|| {
        let previous = std::panic::take_hook();

        std::panic::set_hook(Box::new(move |info| {
            Terminal::restore_screen();
            previous(info);
        }));
    });
}
