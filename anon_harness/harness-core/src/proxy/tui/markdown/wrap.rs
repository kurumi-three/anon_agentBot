//! 折行：按显示宽度把带样式的片段切成终端行。
//!
//! 走两步：先把样式片段摊成字符序列（[`Cell`]）—— 宽度只有按字符算才准（CJK 两列、
//! 组合符零列）；折完再合并回样式片段（[`Segment`]），相邻同样式的字符合成一个 span。

use ratatui::style::Style;
use unicode_width::UnicodeWidthChar;

/// 一段带样式的文本，渲染器的中间表示。
pub(super) struct Segment {
    pub(super) text: String,
    pub(super) style: Style,
}

/// 单个字符 + 样式：折行按字符走，出结果时再合并回 [`Segment`]。
pub(super) struct Cell {
    pub(super) ch: char,
    pub(super) style: Style,
}

impl Cell {
    pub(super) fn width(&self) -> usize {
        self.ch.width().unwrap_or(0)
    }
}

/// 按显示宽度折行：优先断在最后一个空格，断不开就在边界处按字符切。
pub(super) fn wrap(cells: Vec<Cell>, width: usize, at_space: bool) -> Vec<Vec<Cell>> {
    let width = width.max(1);
    let mut lines: Vec<Vec<Cell>> = Vec::new();
    let mut current: Vec<Cell> = Vec::new();
    let mut used = 0usize;

    for cell in cells {
        let char_width = cell.width();

        if used + char_width > width && !current.is_empty() {
            match break_at(&current, at_space) {
                Some(index) => {
                    let tail = current.split_off(index + 1);
                    current.pop(); // 断点处的空格不留在行尾
                    lines.push(std::mem::take(&mut current));
                    used = tail.iter().map(Cell::width).sum();
                    current = tail;
                }
                None => {
                    lines.push(std::mem::take(&mut current));
                    used = 0;
                }
            }
        }

        current.push(cell);
        used += char_width;
    }

    lines.push(current);
    lines
}

/// 折行断点：最后一个空格的下标（不在行首，否则等于没断）。
fn break_at(cells: &[Cell], at_space: bool) -> Option<usize> {
    if !at_space {
        return None;
    }

    cells
        .iter()
        .rposition(|cell| cell.ch == ' ')
        .filter(|index| *index > 0)
}

/// 带样式的片段摊成字符序列：折行按字符算宽度。
pub(super) fn to_cells(segments: Vec<Segment>) -> Vec<Cell> {
    let mut cells = Vec::new();

    for segment in segments {
        for ch in segment.text.chars() {
            cells.push(Cell {
                ch,
                style: segment.style,
            });
        }
    }

    cells
}

/// 字符序列合并回带样式的片段：相邻同样式合成一个 `Span`。
pub(super) fn to_segments(cells: Vec<Cell>) -> Vec<Segment> {
    let mut segments: Vec<Segment> = Vec::new();

    for cell in cells {
        match segments.last_mut() {
            Some(last) if last.style == cell.style => last.text.push(cell.ch),
            _ => segments.push(Segment {
                text: cell.ch.to_string(),
                style: cell.style,
            }),
        }
    }

    segments
}
