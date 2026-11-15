//! 按键 → [`Action`]。raw mode 下 Ctrl+C 不再是 SIGINT，只是一次普通按键。
//!
//! 只保留两套滚动键：`PageUp` / `PageDown` 翻页与滚轮（在 `session` 里映射）。

use crossterm::event::{KeyCode, KeyEvent, KeyModifiers};

use super::app::Action;

pub fn map(key: KeyEvent) -> Action {
    let ctrl = key.modifiers.contains(KeyModifiers::CONTROL);
    let alt = key.modifiers.contains(KeyModifiers::ALT);
    let shift = key.modifiers.contains(KeyModifiers::SHIFT);

    match key.code {
        KeyCode::Char('c') if ctrl => Action::Quit,
        KeyCode::Char('p') if ctrl => Action::Palette,
        KeyCode::Esc => Action::Cancel,
        KeyCode::Tab => Action::Next,
        KeyCode::BackTab => Action::Prev,

        // Shift+Enter 一并当换行：部分终端把它与 Alt+Enter 混发
        KeyCode::Enter if alt || shift => Action::Newline,
        KeyCode::Enter => Action::Submit,

        KeyCode::Backspace => Action::Backspace,
        KeyCode::Delete => Action::Delete,

        KeyCode::Left => Action::MoveLeft,
        KeyCode::Right => Action::MoveRight,
        KeyCode::Up => Action::MoveUp,
        KeyCode::Down => Action::MoveDown,
        KeyCode::Home => Action::LineStart,
        KeyCode::End => Action::LineEnd,

        KeyCode::PageUp => Action::PageUp,
        KeyCode::PageDown => Action::PageDown,

        // 其余带修饰键的组合不产生文本
        KeyCode::Char(ch) if !ctrl && !alt => Action::Insert(ch),
        _ => Action::None,
    }
}
