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

#[cfg(test)]
mod tests {
    use super::*;

    fn key(code: KeyCode) -> KeyEvent {
        KeyEvent::new(code, KeyModifiers::NONE)
    }

    fn with(code: KeyCode, modifiers: KeyModifiers) -> KeyEvent {
        KeyEvent::new(code, modifiers)
    }

    #[test]
    fn enter_submits_and_alt_enter_breaks_line() {
        assert_eq!(map(key(KeyCode::Enter)), Action::Submit);
        assert_eq!(
            map(with(KeyCode::Enter, KeyModifiers::ALT)),
            Action::Newline
        );
        assert_eq!(
            map(with(KeyCode::Enter, KeyModifiers::SHIFT)),
            Action::Newline
        );
    }

    #[test]
    fn ctrl_c_quits_because_raw_mode_swallows_sigint() {
        assert_eq!(
            map(with(KeyCode::Char('c'), KeyModifiers::CONTROL)),
            Action::Quit
        );
    }

    #[test]
    fn escape_clears_input() {
        assert_eq!(map(key(KeyCode::Esc)), Action::ClearInput);
    }

    #[test]
    fn plain_characters_are_inserted_but_modified_ones_are_not() {
        assert_eq!(map(key(KeyCode::Char('好'))), Action::Insert('好'));
        assert_eq!(
            map(with(KeyCode::Char('a'), KeyModifiers::CONTROL)),
            Action::None
        );
        assert_eq!(
            map(with(KeyCode::Char('a'), KeyModifiers::ALT)),
            Action::None
        );
    }

    #[test]
    fn home_and_end_edit_the_input_line() {
        assert_eq!(map(key(KeyCode::Home)), Action::LineStart);
        assert_eq!(map(key(KeyCode::End)), Action::LineEnd);
    }

    #[test]
    fn ctrl_end_jumps_back_to_bottom() {
        assert_eq!(
            map(with(KeyCode::End, KeyModifiers::CONTROL)),
            Action::ScrollToBottom
        );
    }

    #[test]
    fn paging_scrolls_the_transcript() {
        assert_eq!(map(key(KeyCode::PageUp)), Action::PageUp);
        assert_eq!(map(key(KeyCode::PageDown)), Action::PageDown);
        assert_eq!(map(key(KeyCode::Up)), Action::MoveUp);
        assert_eq!(map(key(KeyCode::Down)), Action::MoveDown);
        assert_eq!(
            map(with(KeyCode::Up, KeyModifiers::CONTROL)),
            Action::ScrollUp,
            "Ctrl+↑ 逐行回看对话"
        );
        assert_eq!(
            map(with(KeyCode::Down, KeyModifiers::CONTROL)),
            Action::ScrollDown
        );
    }

    #[test]
    fn unmapped_keys_do_nothing() {
        assert_eq!(map(key(KeyCode::F(5))), Action::None);
    }
}
