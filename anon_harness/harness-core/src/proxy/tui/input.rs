//! 按键 → [`Action`]：把终端按键翻译成编辑器与滚动的意图。
//!
//! 键位与设计文档 `docs/harness-agent-loop.md` 6.4 一致，只有一处调整：
//! `Home` / `End` 归输入框（行首 / 行尾），"回到对话底部并恢复跟随"改用 `Ctrl+End`
//! —— 编辑时按 `End` 的频率远高于滚动回底，让位给编辑更合手。
//! 逐行回看对话同理让位给 `Ctrl+↑` / `Ctrl+↓`（`↑` / `↓` 是输入框光标）。
//!
//! 这里只做映射、不碰状态，因此可以脱开终端单测。

use crossterm::event::{KeyCode, KeyEvent, KeyModifiers};

use super::app::Action;

pub fn map(key: KeyEvent) -> Action {
    let ctrl = key.modifiers.contains(KeyModifiers::CONTROL);
    let alt = key.modifiers.contains(KeyModifiers::ALT);
    let shift = key.modifiers.contains(KeyModifiers::SHIFT);

    match key.code {
        // raw mode 下 Ctrl+C 不再是 SIGINT，只是一次普通按键：必须自己映射成退出
        KeyCode::Char('c') if ctrl => Action::Quit,
        KeyCode::Esc => Action::ClearInput,

        KeyCode::Enter if alt || shift => Action::Newline,
        KeyCode::Enter => Action::Submit,

        KeyCode::Backspace => Action::Backspace,
        KeyCode::Delete => Action::Delete,

        KeyCode::Left => Action::MoveLeft,
        KeyCode::Right => Action::MoveRight,
        KeyCode::Up if ctrl => Action::ScrollUp,
        KeyCode::Down if ctrl => Action::ScrollDown,
        KeyCode::Up => Action::MoveUp,
        KeyCode::Down => Action::MoveDown,
        KeyCode::Home => Action::LineStart,
        KeyCode::End if ctrl => Action::ScrollToBottom,
        KeyCode::End => Action::LineEnd,

        KeyCode::PageUp => Action::PageUp,
        KeyCode::PageDown => Action::PageDown,

        // 其余带修饰键的组合不产生文本
        KeyCode::Char(ch) if !ctrl && !alt => Action::Insert(ch),
        _ => Action::None,
    }
}
