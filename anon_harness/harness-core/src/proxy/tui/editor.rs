//! 输入编辑器：字符缓冲 + 光标，折行结果供渲染与光标定位共用。
//!
//! 内部按 `char` 存而不是字节：中文的增删与光标移动都要按字符走。
//! 折行按**显示宽度**（CJK 占两列），否则光标列与实际画面会对不上。

use unicode_width::UnicodeWidthChar;

/// 折行后的一个视觉行。
pub struct Line {
    pub text: String,
    /// 本行首字符在缓冲区里的下标。
    pub start: usize,
    /// 本行末字符的下标（不含）。
    pub end: usize,
}

impl Line {
    /// 行内第 `column` 个显示列对应的字符下标；超出则取行尾。
    fn index_at(&self, column: u16) -> usize {
        let mut width = 0;

        for (offset, ch) in self.text.chars().enumerate() {
            if width >= usize::from(column) {
                return self.start + offset;
            }

            width += ch.width().unwrap_or(0);
        }

        self.end
    }

    /// 本行的显示宽度。
    fn width(&self) -> u16 {
        self.text
            .chars()
            .map(|ch| ch.width().unwrap_or(0))
            .sum::<usize>() as u16
    }
}

pub struct Editor {
    chars: Vec<char>,
    cursor: usize,
}

impl Editor {
    pub fn new() -> Self {
        Self {
            chars: Vec::new(),
            cursor: 0,
        }
    }

    pub fn is_empty(&self) -> bool {
        self.chars.is_empty()
    }

    pub fn clear(&mut self) {
        self.chars.clear();
        self.cursor = 0;
    }

    /// 取走内容并清空光标（提交时用）。
    pub fn take(&mut self) -> String {
        self.cursor = 0;
        self.chars.drain(..).collect()
    }

    pub fn insert_char(&mut self, ch: char) {
        self.chars.insert(self.cursor, ch);
        self.cursor += 1;
    }

    /// 粘贴：整段插入光标处（换行归一化由调用方负责）。
    pub fn insert_str(&mut self, text: &str) {
        for ch in text.chars() {
            self.insert_char(ch);
        }
    }

    pub fn newline(&mut self) {
        self.insert_char('\n');
    }

    pub fn backspace(&mut self) {
        if self.cursor == 0 {
            return;
        }

        self.cursor -= 1;
        self.chars.remove(self.cursor);
    }

    pub fn delete(&mut self) {
        if self.cursor >= self.chars.len() {
            return;
        }

        self.chars.remove(self.cursor);
    }

    pub fn move_left(&mut self) {
        self.cursor = self.cursor.saturating_sub(1);
    }

    pub fn move_right(&mut self) {
        if self.cursor < self.chars.len() {
            self.cursor += 1;
        }
    }

    /// 上移一行：目标行按当前**显示列**定位（短行落到行尾）。
    pub fn move_up(&mut self, width: usize) {
        let lines = self.lines(width);
        let (row, column) = self.cursor_position(&lines);

        if row == 0 {
            return;
        }

        self.cursor = lines[row - 1].index_at(column);
    }

    pub fn move_down(&mut self, width: usize) {
        let lines = self.lines(width);
        let (row, column) = self.cursor_position(&lines);

        let Some(next) = lines.get(row + 1) else {
            return;
        };

        self.cursor = next.index_at(column);
    }

    pub fn move_line_start(&mut self, width: usize) {
        let lines = self.lines(width);
        let (row, _) = self.cursor_position(&lines);

        self.cursor = lines[row].start;
    }

    pub fn move_line_end(&mut self, width: usize) {
        let lines = self.lines(width);
        let (row, _) = self.cursor_position(&lines);

        self.cursor = lines[row].end;
    }

    /// 把光标放到第 `row` 个视觉行的第 `column` 显示列（鼠标点击）。
    pub fn place_cursor_at(&mut self, row: usize, column: u16, width: usize) {
        let lines = self.lines(width);

        let Some(line) = lines.get(row) else {
            return;
        };

        self.cursor = line.index_at(column);
    }

    /// 按显示宽度折行。永远是至少一行（空输入也有一个空行，光标要落在这里）。
    pub fn lines(&self, width: usize) -> Vec<Line> {
        let width = width.max(1);
        let mut lines = Vec::new();
        let mut start = 0;
        let mut text = String::new();
        let mut used = 0;

        for (index, ch) in self.chars.iter().enumerate() {
            if *ch == '\n' {
                lines.push(Line {
                    text: std::mem::take(&mut text),
                    start,
                    end: index,
                });
                start = index + 1;
                used = 0;
                continue;
            }

            let char_width = ch.width().unwrap_or(0);

            // 放不下就折行：当前行收尾，本字符成为下一行首字
            if used + char_width > width && !text.is_empty() {
                lines.push(Line {
                    text: std::mem::take(&mut text),
                    start,
                    end: index,
                });
                start = index;
                used = 0;
            }

            text.push(*ch);
            used += char_width;
        }

        lines.push(Line {
            text,
            start,
            end: self.chars.len(),
        });

        lines
    }

    /// 光标所在的视觉行与实际显示列。
    pub fn cursor_position(&self, lines: &[Line]) -> (usize, u16) {
        for (row, line) in lines.iter().enumerate() {
            if self.cursor >= line.start && self.cursor <= line.end {
                let column = line
                    .text
                    .chars()
                    .take(self.cursor - line.start)
                    .map(|ch| ch.width().unwrap_or(0))
                    .sum::<usize>();

                return (row, column as u16);
            }
        }

        // 光标总在缓冲范围内；这里只是兜底（理论上到不了）
        let last = lines.len().saturating_sub(1);

        (last, lines.get(last).map_or(0, Line::width))
    }
}

impl Default for Editor {
    fn default() -> Self {
        Self::new()
    }
}
