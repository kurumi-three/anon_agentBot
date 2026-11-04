//! 沙箱审计：只记**变更**（成功与拒绝都记），一行一条 JSON。
//!
//! 落盘位置由宿主决定（默认 `~/.harness/sandbox/fs.jsonl`）。三条纪律：
//!
//! 1. **不记文件内容** —— 避免把密钥写进日志，只记路径与结果；
//! 2. **审计失败不影响操作** —— 写不进日志时打一行 stderr，业务照常；
//! 3. **目录按需创建** —— 遵守"有文件才建子目录"的既有约定。

use std::fs::{self, File, OpenOptions};
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use harness_api::sandbox::SandboxMode;

/// 审计结果分类。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AuditOutcome {
    /// 变更成功。
    Ok,
    /// 被围栏拒绝。
    Denied,
    /// 路径非法（空路径、不合规的额外可写根……）。
    Invalid,
    /// 实际 I/O 失败。
    Failed,
}

impl AuditOutcome {
    /// 落盘用的规范名称。
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Ok => "ok",
            Self::Denied => "denied",
            Self::Invalid => "invalid",
            Self::Failed => "failed",
        }
    }
}

/// 一条审计记录（借用语义，调用方构造一次就丢）。
pub struct AuditEntry<'a> {
    /// 生效的沙箱模式。
    pub mode: SandboxMode,
    /// 操作名：`write` / `createDir` / `remove` / `removeDir` / `rename`。
    pub op: &'a str,
    /// 目标路径。
    pub path: &'a Path,
    /// 改名操作的源路径（其余操作为空）。
    pub from: Option<&'a Path>,
    /// 结果分类。
    pub outcome: AuditOutcome,
    /// 失败原因（成功时为空）。
    pub reason: Option<&'a str>,
    /// 操作耗时。
    pub duration: Duration,
}

/// 审计sink：一个追加写的文件句柄。
pub struct AuditSink {
    file: Mutex<File>,
    path: PathBuf,
}

impl AuditSink {
    /// 打开（或创建）审计文件，父目录按需创建。
    pub fn open(path: &Path) -> io::Result<Self> {
        if let Some(parent) = path.parent()
            && !parent.as_os_str().is_empty()
        {
            fs::create_dir_all(parent)?;
        }

        let file = OpenOptions::new().create(true).append(true).open(path)?;

        Ok(Self {
            file: Mutex::new(file),
            path: path.to_path_buf(),
        })
    }

    /// 审计文件路径（诊断用）。
    pub fn path(&self) -> &Path {
        &self.path
    }

    /// 追加一条记录。写失败只报 stderr，不打断业务。
    pub fn record(&self, entry: &AuditEntry<'_>) {
        let line = render(entry);

        // 锁中毒时继续用里面的句柄：审计不该因为别的线程 panic 而永久失效
        let mut file = self
            .file
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());

        if let Err(error) = writeln!(file, "{line}") {
            log::error!(
                target: "sandbox",
                "审计写入失败（{}）：{error}",
                self.path.display()
            );
        }
    }
}

/// 渲染一条 JSON（不换行；`writeln!` 负责行尾）。
fn render(entry: &AuditEntry<'_>) -> String {
    let mut value = serde_json::json!({
        "ts": unix_seconds(),
        "mode": entry.mode.as_str(),
        "op": entry.op,
        "path": entry.path.to_string_lossy(),
        "result": entry.outcome.as_str(),
        "durationMs": entry.duration.as_millis() as u64,
    });

    if let Some(from) = entry.from {
        value["from"] = serde_json::Value::from(from.to_string_lossy());
    }

    if let Some(reason) = entry.reason {
        value["reason"] = serde_json::Value::from(reason);
    }

    value.to_string()
}

fn unix_seconds() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|elapsed| elapsed.as_secs())
        .unwrap_or_default()
}
