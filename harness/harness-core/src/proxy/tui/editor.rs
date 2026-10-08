//! 多行输入编辑器：逻辑行 + 光标 + 视觉折行映射。
//!
//! 文本量是"用户一次输入"，所以用 `Vec<Vec<char>>` 直接表达逻辑行与光标位置 ——
//! 比 `String` + 字节下标更容易保证光标不会落在 UTF-8 中间。
//! 折行交给 [`super::wrap`]，编辑器只负责"光标落在哪个视觉行的哪一列"。

use unicode_width::UnicodeWidthChar;

use super::wrap;

/// 编辑器的一个视觉行：渲染需要的文本与光标位置都由这里给出。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct VisualLine {
    pub text: String,
    /// 光标是否落在这一行。
    pub cursor: bool,
    /// 光标在本行的显示列（0 起；`cursor` 为假时无意义）。
    pub column: u16,
}

#[derive(Debug, Clone)]
pub struct Editor {
    /// 逻辑行 → 该行的字符（按 char 存，避免 UTF-8 边界问题）。
    lines: Vec<Vec<char>>,
    /// 光标所在的逻辑行。
    row: usize,
    /// 光标在该逻辑行内的字符下标。
    col: usize,
}

impl Editor {
    pub fn new() -> Self {
        Self {
            lines: vec![Vec::new()],
            row: 0,
            col: 0,
        }
    }

    /// 逻辑文本（提交时使用，`\n` 保留）。
    pub fn text(&self) -> String {
        self.lines
            .iter()
            .map(|line| line.iter().collect::<String>())
            .collect::<Vec<_>>()
            .join("\n")
    }

    /// 取走内容并清空：提交是原子动作，不会出现"读了没清"的中间态。
    pub fn take(&mut self) -> String {
        let text = self.text();
        self.clear();
        text
    }

    pub fn is_empty(&self) -> bool {
        self.lines.len() == 1 && self.lines[0].is_empty()
    }

    pub fn clear(&mut self) {
        self.lines.clear();
        self.lines.push(Vec::new());
        self.row = 0;
        self.col = 0;
    }

    pub fn insert_char(&mut self, ch: char) {
        self.lines[self.row].insert(self.col, ch);
        self.col += 1;
    }

    /// 在光标处断行（Alt+Enter）。
    pub fn insert_newline(&mut self) {
        let tail = self.lines[self.row].split_off(self.col);
        self.lines.insert(self.row + 1, tail);
        self.row += 1;
        self.col = 0;
    }

    pub fn backspace(&mut self) {
        if self.col > 0 {
            self.col -= 1;
            self.lines[self.row].remove(self.col);
            return;
        }

        // 行首退格 = 与上一行合并；第一行行首则不动
        if self.row == 0 {
            return;
        }

        let merged = self.lines.remove(self.row);
        self.row -= 1;
        self.col = self.lines[self.row].len();
        self.lines[self.row].extend(merged);
    }

    pub fn delete(&mut self) {
        if self.col < self.lines[self.row].len() {
            self.lines[self.row].remove(self.col);
            return;
        }

        // 行尾删除 = 把下一行并上来；最后一行行尾则不动
        if self.row + 1 >= self.lines.len() {
            return;
        }

        let merged = self.lines.remove(self.row + 1);
        self.lines[self.row].extend(merged);
    }

    pub fn move_left(&mut self) {
        if self.col > 0 {
            self.col -= 1;
            return;
        }

        // 行首左移 = 跳到上一行行尾
        if self.row == 0 {
            return;
        }

        self.row -= 1;
        self.col = self.lines[self.row].len();
    }

    pub fn move_right(&mut self) {
        if self.col < self.lines[self.row].len() {
            self.col += 1;
            return;
        }

        // 行尾右移 = 跳到下一行行首
        if self.row + 1 >= self.lines.len() {
            return;
        }

        self.row += 1;
        self.col = 0;
    }

    /// 上移一行：目标是**逻辑行**（软折行的行内上下移动留待需要时再做）。
    pub fn move_up(&mut self) {
        if self.row == 0 {
            return;
        }

        self.row -= 1;
        self.col = self.col.min(self.lines[self.row].len());
    }

    pub fn move_down(&mut self) {
        if self.row + 1 >= self.lines.len() {
            return;
        }

        self.row += 1;
        self.col = self.col.min(self.lines[self.row].len());
    }

    pub fn move_line_start(&mut self) {
        self.col = 0;
    }

    pub fn move_line_end(&mut self) {
        self.col = self.lines[self.row].len();
    }

    /// 当前宽度下的全部视觉行，光标位置一并算好。
    ///
    /// 渲染只消费这个结果：折行与光标定位用同一份计算，两者不会漂移。
    pub fn visual_lines(&self, width: usize) -> Vec<VisualLine> {
        let width = wrap::width_of(width);
        let mut result = Vec::new();

        for (index, chars) in self.lines.iter().enumerate() {
            let ranges = wrap::ranges(chars, width);
            let cursor_row = if index == self.row {
                Some(wrap::range_of(&ranges, self.col))
            } else {
                None
            };

            for (offset, range) in ranges.iter().enumerate() {
                let cursor = cursor_row == Some(offset);

                result.push(VisualLine {
                    text: chars[range.clone()].iter().collect(),
                    cursor,
                    column: if cursor {
                        Editor::column_of(chars, range, self.col)
                    } else {
                        0
                    },
                });
            }
        }

        result
    }

    /// 视觉行 → (逻辑行, 该视觉行覆盖的字符区间)。
    ///
    /// 鼠标点击要把"屏幕上的某一行某一列"翻译回"文本里的第几个字符"，
    /// 需要的正是这份布局；与 [`Editor::visual_lines`] 共用同一套折行算法。
    fn visual_layout(&self, width: usize) -> Vec<(usize, std::ops::Range<usize>)> {
        let width = wrap::width_of(width);

        self.lines
            .iter()
            .enumerate()
            .flat_map(|(line, chars)| {
                wrap::ranges(chars, width)
                    .into_iter()
                    .map(move |range| (line, range))
            })
            .collect()
    }

    /// 把光标放到「视觉行 + 显示列」处（鼠标点击用）。
    ///
    /// 坐标越界或落在宽字符中间时，收敛到最近的字符合法边界 —— 点击永远不该 panic。
    pub fn place_cursor_at(&mut self, visual_row: usize, column: u16, width: usize) {
        let layout = self.visual_layout(width);

        let Some((line, range)) = layout.get(visual_row).cloned() else {
            return; // 点在内容下方：光标不动
        };

        let chars = &self.lines[line];
        let mut used = 0u16;
        let mut col = range.start;

        // 走到"下一个字符会越过点击列"为止
        while col < range.end {
            let cell = chars[col].width().unwrap_or(0) as u16;

            if used + cell > column {
                break;
            }

            used += cell;
            col += 1;
        }

        self.row = line;
        self.col = col;
    }

    /// 粘贴：把整段文本插到光标处，换行拆成多行。
    ///
    /// 不做逐字符的按键模拟 —— 粘贴一次到达（bracketed paste），一次插入更省事也不会漏。
    pub fn insert_str(&mut self, text: &str) {
        let mut lines = text.split('\n');

        if let Some(first) = lines.next() {
            for ch in first.chars() {
                self.insert_char(ch);
            }
        }

        for line in lines {
            self.insert_newline();

            for ch in line.chars() {
                self.insert_char(ch);
            }
        }
    }

    /// 光标在视觉行内的显示列：从行首累计到光标所在字符的宽度。
    fn column_of(chars: &[char], range: &std::ops::Range<usize>, col: usize) -> u16 {
        let end = col.min(range.end);

        chars[range.start..end]
            .iter()
            .map(|ch| ch.width().unwrap_or(0))
            .sum::<usize>() as u16
    }
}

impl Default for Editor {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 把视觉行还原成 `(文本, 是否有光标, 列)`，方便断言。
    fn rows(editor: &Editor, width: usize) -> Vec<(String, bool, u16)> {
        editor
            .visual_lines(width)
            .into_iter()
            .map(|line| (line.text, line.cursor, line.column))
            .collect()
    }

    #[test]
    fn typing_and_moving_the_cursor() {
        let mut editor = Editor::new();

        for ch in "abc".chars() {
            editor.insert_char(ch);
        }

        assert_eq!(editor.text(), "abc");

        editor.move_left();
        editor.insert_char('X');

        assert_eq!(editor.text(), "abXc", "插入发生在光标处");
    }

    #[test]
    fn backspace_at_line_start_merges_with_previous_line() {
        let mut editor = Editor::new();
        editor.insert_char('a');
        editor.insert_newline();
        editor.insert_char('b');

        editor.backspace();
        assert_eq!(editor.text(), "a\n", "第一次退格删掉字符本身");

        editor.backspace();
        assert_eq!(editor.text(), "a", "第二次退格在行首，删掉换行符");
        assert_eq!(rows(&editor, 10), vec![("a".to_string(), true, 1)]);
    }

    #[test]
    fn delete_at_line_end_merges_next_line() {
        let mut editor = Editor::new();
        editor.insert_char('a');
        editor.insert_newline();
        editor.insert_char('b');
        editor.move_up();
        editor.move_line_end();
        editor.delete();

        assert_eq!(editor.text(), "ab");
    }

    #[test]
    fn delete_on_last_position_does_nothing() {
        let mut editor = Editor::new();
        editor.insert_char('a');
        editor.delete();

        assert_eq!(editor.text(), "a");
    }

    #[test]
    fn take_returns_text_and_resets_editor() {
        let mut editor = Editor::new();
        editor.insert_char('好');
        editor.insert_newline();
        editor.insert_char('a');

        assert_eq!(editor.take(), "好\na");
        assert!(editor.is_empty());
        assert_eq!(rows(&editor, 10), vec![(String::new(), true, 0)]);
    }

    #[test]
    fn visual_rows_wrap_long_line() {
        let mut editor = Editor::new();

        for ch in "abcdef".chars() {
            editor.insert_char(ch);
        }

        assert_eq!(
            rows(&editor, 4),
            vec![("abcd".to_string(), false, 0), ("ef".to_string(), true, 2),]
        );
    }

    #[test]
    fn cursor_column_uses_display_width() {
        let mut editor = Editor::new();

        // 两个字宽字符 = 4 列，光标在最末 → 列 4
        for ch in "你好".chars() {
            editor.insert_char(ch);
        }

        assert_eq!(rows(&editor, 10), vec![("你好".to_string(), true, 4)]);
    }

    #[test]
    fn cursor_at_soft_break_stays_on_previous_row_end() {
        let mut editor = Editor::new();

        for ch in "abcde".chars() {
            editor.insert_char(ch);
        }

        // 光标在第二个视觉行；左移一格回到逻辑行内，渲染上属于**第一个**视觉行行末
        editor.move_left();

        assert_eq!(
            rows(&editor, 4),
            vec![("abcd".to_string(), true, 4), ("e".to_string(), false, 0),]
        );

        editor.insert_char('X');

        assert_eq!(editor.text(), "abcdXe", "左移只在逻辑行内移动，不跨行");
        assert_eq!(
            rows(&editor, 4),
            vec![("abcd".to_string(), false, 0), ("Xe".to_string(), true, 1),]
        );
    }

    #[test]
    fn empty_editor_renders_one_visual_row() {
        let editor = Editor::new();

        assert_eq!(rows(&editor, 10), vec![(String::new(), true, 0)]);
    }

    #[test]
    fn multiline_visual_rows_follow_line_order() {
        let mut editor = Editor::new();
        editor.insert_char('你');
        editor.insert_newline();
        editor.insert_char('a');

        assert_eq!(
            rows(&editor, 10),
            vec![("你".to_string(), false, 0), ("a".to_string(), true, 1)]
        );
    }
}
