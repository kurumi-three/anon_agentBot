//! Windows 后端（首版 fail-closed 骨架）：探测恒失败，`exec` 返回 `Unavailable`。

use harness_api::sandbox::Enforcement;

/// 探测结果（骨架阶段不会构造）。
pub struct ProbeInfo {
    /// 完整性。
    pub enforcement: Enforcement,
    /// 能力备注。
    pub note: String,
}

/// 探测：受限令牌 + Job Object 尚未落地，命令不会被无隔离执行。
pub fn probe() -> Result<ProbeInfo, String> {
    Err("Windows 受限令牌 + Job Object 后端尚未落地（首版骨架）".to_string())
}
