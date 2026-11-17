//! `run_command`：在沙箱里执行一次程序，把 stdout / stderr 与退出状态如实带回。
//!
//! 行为对齐 dsh 的 `bash` 工具：非零退出 / 超时 / 信号终止都**不是**工具失败，正文回给
//! 模型由它自行改道；只有"命令根本没跑"（执行后端不可用、spawn 失败、沙箱拒绝执行）
//! 才算失败。
//!
//! 不绑 shell：需要管道 / 重定向时，让模型自己 `program: "bash", args: ["-c", "..."]`
//! （Windows 上是 `cmd /c`），工具本身只做 argv。
//!
//! # 边界纪律
//!
//! - 执行一律走 `harness:exec`，不直连 `std::process`；
//! - 环境由工具**全量**给出：宿主只带 `PATH` / locale 这类，不把凭据类变量漏给命令；
//! - 沙箱策略随调用传入，执行后端按同一份策略隔离。

use std::collections::BTreeMap;
use std::path::PathBuf;
use std::time::Duration;

use harness_api::sandbox::exec::{ExecOutcome, ExecRequest, ExecStatus};
use harness_api::tool::{Tool, ToolContext, ToolOutcome};
use serde::Deserialize;

use super::support;

/// 模型可见名。
pub const NAME: &str = "run_command";

/// stdin 内容上限（字节）。
const MAX_STDIN_BYTES: usize = 64 * 1024;
/// 输出上限：0 = 用执行配置的上限（stdout / stderr 各自），工具不额外放宽。
const OUTPUT_LIMIT: usize = 0;

/// 内置工具实例（登记进 `harness:tool`）。
pub static TOOL: RunCommand = RunCommand;

/// 命令执行工具。
pub struct RunCommand;

#[derive(Debug, Deserialize)]
struct Args {
    /// 要执行的程序；相对名按 `PATH` 解析。
    program: String,
    /// 命令行参数（不含 argv[0]）。
    args: Option<Vec<String>>,
    /// 工作目录；省略用会话工作区，相对路径按工作区解析。
    cwd: Option<String>,
    /// 环境变量追加 / 覆盖。
    env: Option<BTreeMap<String, String>>,
    /// 一次性写入的标准输入。
    stdin: Option<String>,
    /// 超时（毫秒）；省略或 0 用执行配置的默认上限，只能被收紧。
    timeout_ms: Option<u64>,
}

impl Tool for RunCommand {
    fn name(&self) -> &'static str {
        NAME
    }

    fn description(&self) -> &'static str {
        "在沙箱里执行一次程序，返回 stdout / stderr 与退出状态；非零退出、超时、信号都不算工具失败。"
    }

    fn parameters(&self) -> &'static str {
        r#"{"type":"object","properties":{"program":{"type":"string","description":"要执行的程序；相对名按 PATH 解析，含路径分隔符时按 cwd 解析"},"args":{"type":"array","items":{"type":"string"},"description":"命令行参数（不含 argv[0]）"},"cwd":{"type":"string","description":"工作目录；省略用会话工作区，相对路径按工作区解析"},"env":{"type":"object","additionalProperties":{"type":"string"},"description":"追加或覆盖的环境变量；宿主只提供 PATH / HOME / TMPDIR / locale"},"stdin":{"type":"string","description":"一次性写入的标准输入（上限 64 KiB）"},"timeout_ms":{"type":"integer","minimum":0,"maximum":3600000,"description":"超时毫秒；省略或 0 用执行配置的默认上限，只能被收紧"}},"required":["program"]}"#
    }

    fn execute(&self, arguments: &str, context: &ToolContext) -> ToolOutcome {
        match self.run(arguments, context) {
            Ok(content) => ToolOutcome::ok(content),
            Err(error) => ToolOutcome::failed(error),
        }
    }
}

impl RunCommand {
    fn run(&self, arguments: &str, context: &ToolContext) -> Result<String, String> {
        let args: Args = support::parse_args(arguments)?;

        if args.program.trim().is_empty() {
            return Err("program 不能为空".to_string());
        }

        let stdin = args.stdin.unwrap_or_default();

        if stdin.len() > MAX_STDIN_BYTES {
            return Err(format!(
                "stdin 过大（{} 字节，上限 {MAX_STDIN_BYTES} 字节）",
                stdin.len()
            ));
        }

        let overrides = args.env.unwrap_or_default();
        validate_env(&overrides)?;

        let cwd = resolve_cwd(context, args.cwd.as_deref())?;
        let exec = support::exec()?;

        let request = ExecRequest {
            program: PathBuf::from(args.program.trim()),
            args: args.args.unwrap_or_default(),
            cwd,
            env: command_env(&overrides),
            stdin: stdin.into_bytes(),
            timeout: Duration::from_millis(args.timeout_ms.unwrap_or(0)),
            output_limit: OUTPUT_LIMIT,
            label: Some("tool:run_command".to_string()),
        };

        let outcome = exec
            .exec(&request, context.policy)
            .map_err(|error| error.to_string())?;

        // 命令从未执行：这是基础设施问题，不是命令结果
        if let ExecStatus::Unavailable { reason } = &outcome.status {
            return Err(format!("执行沙箱不可用（命令未执行）：{reason}"));
        }

        Ok(render(&outcome))
    }
}

/// 工作目录：显式给出时按工作区解析并校验存在；否则用会话工作区。
fn resolve_cwd(context: &ToolContext, raw: Option<&str>) -> Result<PathBuf, String> {
    let Some(raw) = raw.filter(|raw| !raw.trim().is_empty()) else {
        return Ok(context.policy.workspace_root.clone());
    };

    let path = support::resolve_path(context.policy, raw)?;
    let fs = support::fs()?;
    let metadata = fs.stat(&path).map_err(|error| error.to_string())?;

    if !metadata.is_dir {
        return Err(format!("cwd 不是目录：{}", path.display()));
    }

    Ok(path)
}

/// 环境：全量给出，不继承宿主全量。
///
/// `PATH` 是程序名解析的依据；`HOME` / `TMPDIR` 指到平台临时区（可写根内）；
/// 其余只带 locale 这类无害变量，凭据类变量一律不传。
fn command_env(overrides: &BTreeMap<String, String>) -> Vec<(String, String)> {
    let temp = std::env::temp_dir();
    let mut env = Vec::with_capacity(overrides.len() + 6);

    let path = std::env::var("PATH").unwrap_or_else(|_| "/usr/local/bin:/usr/bin:/bin".to_string());
    env.push(("PATH".to_string(), path));

    for key in ["LANG", "LC_ALL", "TERM"] {
        if let Ok(value) = std::env::var(key) {
            env.push((key.to_string(), value));
        }
    }

    env.push(("HOME".to_string(), temp.display().to_string()));
    env.push(("TMPDIR".to_string(), temp.display().to_string()));

    for (key, value) in overrides {
        match env.iter_mut().find(|(name, _)| name == key) {
            Some(slot) => slot.1 = value.clone(),
            None => env.push((key.clone(), value.clone())),
        }
    }

    env
}

fn validate_env(env: &BTreeMap<String, String>) -> Result<(), String> {
    for (key, value) in env {
        if key.is_empty() {
            return Err("env 的变量名不能为空".to_string());
        }

        if key.contains('=') || key.contains('\0') {
            return Err(format!("env 变量名非法：{key}"));
        }

        if value.contains('\0') {
            return Err(format!("env 变量 {key} 的值含 NUL"));
        }
    }

    Ok(())
}

/// 结果渲染：输出体在前，状态标记在后（与 dsh `bash` 的模型可见格式对齐）。
///
/// 非零退出、超时、信号都只是标记，不是工具错误 —— 由模型决定怎么反应。
fn render(outcome: &ExecOutcome) -> String {
    let stdout = String::from_utf8_lossy(&outcome.stdout);
    let stderr = String::from_utf8_lossy(&outcome.stderr);
    let mut text = String::new();

    if !stdout.is_empty() {
        text.push_str(&stdout);
    }

    if !stderr.is_empty() {
        if !text.is_empty() && !text.ends_with('\n') {
            text.push('\n');
        }

        text.push_str("[stderr]\n");
        text.push_str(&stderr);
    }

    if text.is_empty() {
        text.push_str("(no output)");
    }

    let mut markers = Vec::new();

    if outcome.truncated {
        markers.push("[output truncated: 超出执行配置的单流上限，只保留前缀]".to_string());
    }

    match &outcome.status {
        ExecStatus::Exited(0) => {}
        ExecStatus::Exited(code) => markers.push(format!("[exit code: {code}]")),
        ExecStatus::Signaled(signal) => markers.push(format!("[killed by signal: {signal}]")),
        ExecStatus::TimedOut => markers.push("[timed out]".to_string()),
        // 上面已经拦掉；这里保持穷尽，行为与"未执行"一致
        ExecStatus::Unavailable { reason } => markers.push(format!("[not executed: {reason}]")),
    }

    for marker in markers {
        if !text.ends_with('\n') {
            text.push('\n');
        }

        text.push_str(&marker);
    }

    text
}
