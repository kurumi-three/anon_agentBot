//! 启动代理的名字归一化。
//!
//! 注册时给的是完整身份（`harness:tui`），查找时可能只给名字（`tui`）——
//! 两者都归一成**名字**再落表 / 查表。
//!
//! 为什么可以这样：启动方式是**全局唯一**的（一个宿主同一时刻只有一种），
//! 所以命名空间不参与匹配，只作来源标注。这与 service 刻意相反：
//! 服务同名可并存，接口身份必须带命名空间。

/// 取出身份里的名字部分：`harness:tui` → `tui`，`tui` → `tui`。
///
/// 名字为空（`""`、`harness:`）时返回 `None` —— 空名字不是合法身份，
/// 放它进表会让「按名字查找」失去意义。
pub fn name_of(key: &str) -> Option<&str> {
    let name = key.rsplit(':').next().unwrap_or(key);

    (!name.is_empty()).then_some(name)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn full_identity_keeps_only_the_name() {
        assert_eq!(name_of("harness:tui"), Some("tui"));
        assert_eq!(name_of("hello:web"), Some("web"));
    }

    #[test]
    fn bare_name_passes_through() {
        assert_eq!(name_of("tui"), Some("tui"));
    }

    #[test]
    fn extra_colons_take_the_last_segment() {
        assert_eq!(name_of("a:b:tui"), Some("tui"));
    }

    #[test]
    fn empty_name_is_not_an_identity() {
        assert_eq!(name_of(""), None);
        assert_eq!(name_of("harness:"), None);
    }
}
