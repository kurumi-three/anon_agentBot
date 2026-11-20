//! 内置工具的共用件：服务取用、路径解析、参数解析与模型可见信封。

use std::path::{Path, PathBuf};

use harness_api::event::EventService;
use harness_api::sandbox::SandboxPolicy;
use harness_api::sandbox::exec::SandboxRunner;
use harness_api::sandbox::fs::FileSystem;

/// 取 `harness:fs`。
///
/// 只在**执行时**取，不在登记时缓存：插件接替文件服务后，内置工具立刻跟着换实现。
pub fn fs() -> Result<&'static dyn FileSystem, String> {
    let fs = unsafe { crate::service::get::<dyn FileSystem>() };

    fs.ok_or_else(|| "文件服务不可用（harness:fs）".to_string())
}

/// 取 `harness:event`。
///
/// 与 [`fs`] 同一条纪律：执行时才取。提问工具靠它把 `QuestionRequested` 派发出去，
/// 有没有界面应答由监听器决定。
pub fn events() -> Result<&'static dyn EventService, String> {
    let events = unsafe { crate::service::get::<dyn EventService>() };

    events.ok_or_else(|| "事件服务不可用（harness:event）".to_string())
}

/// 取 `harness:exec`。
///
/// 与 [`fs`] 同一条纪律：执行时才取，插件接替执行后端后，工具立刻跟着换实现。
pub fn exec() -> Result<&'static dyn SandboxRunner, String> {
    let runner = unsafe { crate::service::get::<dyn SandboxRunner>() };

    runner.ok_or_else(|| "执行服务不可用（harness:exec）".to_string())
}

/// 解析模型给的路径：绝对路径原样用，相对路径按会话工作区拼接。
///
/// 只做拼接，不做围栏判定 —— 围栏归 `harness:fs`（它拿到策略后自己检查）。
pub fn resolve_path(policy: &SandboxPolicy, raw: &str) -> Result<PathBuf, String> {
    if raw.trim().is_empty() {
        return Err("path 不能为空".to_string());
    }

    let path = Path::new(raw);

    if path.is_absolute() {
        return Ok(path.to_path_buf());
    }

    Ok(policy.workspace_root.join(path))
}

/// 解析模型给的 JSON 参数。
///
/// 契约层不认识 JSON，所以解析发生在工具里（与提供商解析 `LoadSpec::params` 同一条规律）。
pub fn parse_args<T: serde::de::DeserializeOwned>(arguments: &str) -> Result<T, String> {
    serde_json::from_str(arguments).map_err(|error| format!("参数不是合法 JSON：{error}"))
}

/// 统一的模型可见输出信封（与 dsh 的 read / write 工具同形）。
pub fn envelope(path: &Path, body: &str) -> String {
    format!(
        "<path>{}</path>\n<type>file</type>\n<content>\n{body}\n</content>",
        path.display()
    )
}
