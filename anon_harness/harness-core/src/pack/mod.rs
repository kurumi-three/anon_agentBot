//! 包目录：character / skill 的容器与文件加载（服务身份 `harness:pack`）。
//!
//! ```text
//! 启动期（一次）  ~/.harness/{agents,characters,skills}/*.md → 容器登记 → 服务表
//! 调用期（按需）  模型调 use_pack(kind, name) → 正文进上下文
//! ```
//!
//! 包是**数据**，容器只做登记与取用；执行能力的扩展点在
//! [`crate::tool`] 与宿主服务，不在本模块。

mod container;
pub mod loader;

pub use container::SERVICE;
pub use harness_api::pack::{PackKind, PackService};

/// 包名的协议约束：ASCII 字母、数字、下划线、连字符，最长 64 字节。
///
/// 名字同时是文件名（`<name>.md`）与 `use_pack` 的入参，所以规则只在这里写一次 ——
/// 文件加载与配置校验都取它，不各写一套。
pub const MAX_NAME_LEN: usize = 64;

/// 包名是否合法。
pub fn valid_name(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= MAX_NAME_LEN
        && name
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || byte == b'_' || byte == b'-')
}

/// 从服务表取容器：宿主启动阶段与插件走的是同一条路、同一个实例。
pub fn service() -> Result<&'static dyn PackService, String> {
    let packs = unsafe { crate::service::get::<dyn PackService>() };

    packs.ok_or_else(|| "包目录不可用（服务表里没有 harness:pack）".to_string())
}

/// 一行摘要，给启动日志用：`共 2 个（character 1、skill 1、agent 0）`。
pub fn label(packs: &dyn PackService) -> String {
    let all = packs.list(None);

    if all.is_empty() {
        return "（无）".to_string();
    }

    let count = |kind: PackKind| all.iter().filter(|pack| pack.kind == kind).count();

    format!(
        "共 {} 个（character {}、skill {}、agent {}）",
        all.len(),
        count(PackKind::Character),
        count(PackKind::Skill),
        count(PackKind::Agent),
    )
}
