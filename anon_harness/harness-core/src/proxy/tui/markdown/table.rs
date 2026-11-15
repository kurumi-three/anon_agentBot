//! 表格排版：列宽取各列最宽内容，整体放不下就压最宽的列。
//!
//! 终端里没有能自动换行的表格，所以这里只做三件事：定列宽（[`shrink`]）、按对齐方式
//! 补齐或截断（[`pad`]）、去掉行尾补位的空白（[`trim_end`]）。

use pulldown_cmark::Alignment;
use ratatui::text::Span;
use unicode_width::{UnicodeWidthChar, UnicodeWidthStr};

/// 表格列之间的间隔（` │ `）。
pub(super) const GAP: usize = 3;
/// 表格列的最小宽度：再窄就只能显示省略号。
const MIN_COLUMN: usize = 3;

/// 去掉行尾补位的空格：表格最后一列不该拖一串空白。
pub(super) fn trim_end(spans: &mut [Span<'static>]) {
    if let Some(last) = spans.last_mut() {
        last.content = last.content.trim_end().to_string().into();
    }
}

/// 压到 `available` 列以内：每次压最宽的一列，保证各列尽量均衡。
pub(super) fn shrink(widths: &mut [usize], available: usize) {
    let gap = GAP * widths.len().saturating_sub(1);

    while widths.iter().sum::<usize>() + gap > available {
        let Some(widest) = widths
            .iter()
            .enumerate()
            .filter(|(_, width)| **width > MIN_COLUMN)
            .max_by_key(|(_, width)| **width)
            .map(|(index, _)| index)
        else {
            break;
        };

        widths[widest] -= 1;
    }
}

/// 单元格按列宽对齐；超宽截断并补省略号。
pub(super) fn pad(text: &str, width: usize, alignment: Option<&Alignment>) -> String {
    let (fitted, used) = if text.width() <= width {
        (text.to_string(), text.width())
    } else {
        let mut truncated = String::new();
        let mut used = 0usize;

        for ch in text.chars() {
            let char_width = ch.width().unwrap_or(0);

            if used + char_width > width.saturating_sub(1) {
                break;
            }

            truncated.push(ch);
            used += char_width;
        }

        truncated.push('…');
        (truncated, used + 1)
    };

    let fill = width.saturating_sub(used);

    match alignment {
        Some(Alignment::Right) => format!("{}{fitted}", " ".repeat(fill)),
        Some(Alignment::Center) => {
            let left = fill / 2;
            format!("{}{fitted}{}", " ".repeat(left), " ".repeat(fill - left))
        }
        _ => format!("{fitted}{}", " ".repeat(fill)),
    }
}
