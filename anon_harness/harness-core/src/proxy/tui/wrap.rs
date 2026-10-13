//! 按**显示宽度**折行的公共算法：输入编辑器与对话区渲染共用，避免两处各写一遍。
//!
//! 规则：硬断（不找词边界），每个视觉行的显示宽度不超过 `width`；
//! CJK 等宽字符按两列计（`unicode-width`），所以中文不会挤破边框。
//! 硬断而非词边界折行是有意选择 —— 中英混排下词边界的收益有限，而硬断的行为
//! 是确定的、可单测的。

use std::ops::Range;

use unicode_width::UnicodeWidthChar;

/// 宽度兜底：0 会让折行退化成"每行放不下一个字符"的死循环。
pub fn width_of(width: usize) -> usize {
    width.max(1)
}

/// 把一行字符切成若干视觉行区间（半开区间，互不重叠且覆盖全部下标）。
///
/// 空行返回一个空区间 `0..0` —— 渲染时空行也要占一行。
pub fn ranges(chars: &[char], width: usize) -> Vec<Range<usize>> {
    let width = width_of(width);
    let mut result = Vec::new();
    let mut start = 0;
    let mut used = 0;

    for (index, ch) in chars.iter().enumerate() {
        // 零宽字符（组合符号等）按 1 列兜底：否则光标会卡在原地不动
        let cell = ch.width().unwrap_or(0).max(1);

        if used + cell > width {
            result.push(start..index);
            start = index;
            used = 0;
        }

        used += cell;
    }

    result.push(start..chars.len());
    result
}

/// 列 `col` 落在哪个视觉行。
///
/// 取第一个能容纳它的行：软换行点上 `col` 同时等于上一行的末尾与下一行的开头，
/// 归属**上一行行末**更符合"光标停在折行前"的直觉。
pub fn range_of(ranges: &[Range<usize>], col: usize) -> usize {
    ranges
        .iter()
        .position(|range| col <= range.end)
        .unwrap_or_else(|| ranges.len().saturating_sub(1))
}

/// 把一段文本折成多行字符串（原有换行保留）。
pub fn lines(text: &str, width: usize) -> Vec<String> {
    let mut result = Vec::new();

    for line in text.split('\n') {
        let chars: Vec<char> = line.chars().collect();

        for range in ranges(&chars, width) {
            result.push(chars[range].iter().collect());
        }
    }

    result
}

#[cfg(test)]
mod tests {
    use super::*;

    fn chars(text: &str) -> Vec<char> {
        text.chars().collect()
    }

    #[test]
    fn ascii_wraps_on_width() {
        let ranges = ranges(&chars("abcdef"), 4);

        assert_eq!(ranges, vec![0..4, 4..6]);
    }

    #[test]
    fn wide_characters_count_two_columns() {
        // 「你好」= 4 列，「世界」= 4 列：宽度 4 时一行放两个字
        let ranges = ranges(&chars("你好世界"), 4);

        assert_eq!(ranges, vec![0..2, 2..4]);
    }

    #[test]
    fn wide_character_never_splits_across_lines() {
        // 宽度 3：「你」(2) 后放不下「好」(2)，于是「好」整字换行
        let ranges = ranges(&chars("你好"), 3);

        assert_eq!(ranges, vec![0..1, 1..2]);
    }

    #[test]
    fn zero_width_is_clamped_to_one() {
        // 宽度 0 也必须能推进，否则折行会死循环
        let ranges = ranges(&chars("ab"), 0);

        assert_eq!(ranges, vec![0..1, 1..2]);
        assert_eq!(width_of(0), 1);
    }

    #[test]
    fn empty_line_still_takes_one_visual_row() {
        assert_eq!(ranges(&[], 10), vec![0..0]);
    }

    #[test]
    fn ranges_cover_every_index() {
        let text = chars("你好abc世界");
        let ranges = ranges(&text, 5);
        let covered: usize = ranges.iter().map(|range| range.len()).sum();

        assert_eq!(covered, text.len(), "视觉行必须覆盖全部字符");
        assert_eq!(ranges.first().unwrap().start, 0);
        assert_eq!(ranges.last().unwrap().end, text.len());

        for pair in ranges.windows(2) {
            assert_eq!(pair[0].end, pair[1].start, "视觉行之间不能有缝");
        }
    }

    #[test]
    fn cursor_at_soft_break_belongs_to_previous_row() {
        let ranges = ranges(&chars("abcdef"), 4);

        assert_eq!(range_of(&ranges, 4), 0, "折行点归属上一行行末");
        assert_eq!(range_of(&ranges, 5), 1);
        assert_eq!(range_of(&ranges, 0), 0);
    }

    #[test]
    fn text_lines_keep_existing_newlines() {
        assert_eq!(lines("ab\ncd", 10), vec!["ab", "cd"]);
        assert_eq!(lines("", 10), vec![""]);
    }
}
