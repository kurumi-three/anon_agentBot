//! 文本替换：命中数、唯一性与结果拼接。
//!
//! 单独成模块是为了让"到底改了哪一处"这件事可以被单独验证 ——
//! 它不碰文件系统、不看工具参数，输入输出都是纯文本。

/// 把 `old` 换成 `new`，返回（替换后的文本, 命中次数）。
///
/// 规则：
/// - `old` 为空直接拒绝（空串会命中每一处，等于"随机插入"）；
/// - `old == new` 拒绝（没有任何变化，多半是模型搞混了参数）；
/// - 命中 0 次拒绝并提示先核对原文；
/// - 命中多处时要求 `replace_all`，否则报出命中次数让调用方自己决定。
pub fn apply(
    text: &str,
    old: &str,
    new: &str,
    replace_all: bool,
) -> Result<(String, usize), String> {
    if old.is_empty() {
        return Err("old_string 不能为空：空串会命中每一处".to_string());
    }

    if old == new {
        return Err("old_string 与 new_string 相同，没有可改的东西".to_string());
    }

    let hits = text.matches(old).count();

    if hits == 0 {
        return Err(format!(
            "文件里没有找到 old_string（{} 字符）：先 read_file 核对原文，注意缩进与空行",
            old.chars().count()
        ));
    }

    if hits > 1 && !replace_all {
        return Err(format!(
            "old_string 命中 {hits} 处；补充上下文让它唯一，或传 replace_all: true"
        ));
    }

    let replaced = if replace_all {
        text.replace(old, new)
    } else {
        text.replacen(old, new, 1)
    };

    Ok((replaced, hits))
}
