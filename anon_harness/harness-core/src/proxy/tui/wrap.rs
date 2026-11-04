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
