//! `SandboxRunner` 实现：选后端 → 包装命令 → 执行 → 如实带回结果。
//!
//! fail-closed 是硬约束：没有可用后端时返回 [`ExecStatus::Unavailable`]，
//! **绝不**把原始命令透传出去。`danger-full-access` 是唯一的例外，而且那是
//! 调用方显式选择的策略，不是后端缺失。

use std::process::Command;
use std::time::{Duration, Instant};

use harness_api::sandbox::exec::{
    ExecOutcome, ExecRequest, ExecStatus, RunnerCapability, SandboxError, SandboxRunner,
};
use harness_api::sandbox::{Enforcement, SandboxMode, SandboxPolicy};

use super::bwrap;
use super::probe::{self, Backend};
use super::process::{self, ChildRegistry, LaunchSpec, RawOutcome};
use super::settings::ExecutionSettings;

/// 执行器：宿主生命周期内只探测一次后端，结果缓存。
pub struct Runner {
    backend: Backend,
    enforcement: Enforcement,
    note: String,
    settings: ExecutionSettings,
    children: ChildRegistry,
}

impl Runner {
    /// 探测后端（会真实执行一次 read-only profile）。
    pub fn detect(settings: ExecutionSettings) -> Self {
        let detection = probe::detect(&settings);

        Self {
            backend: detection.backend,
            enforcement: detection.enforcement,
            note: detection.note,
            settings,
            children: ChildRegistry::default(),
        }
    }

    /// 宿主退出：杀掉仍在运行的孩子，不留孤儿。
    pub fn shutdown(&self) {
        self.children.kill_all();
    }

    fn run(
        &self,
        command: Command,
        request: &ExecRequest,
        timeout: Duration,
        limit: usize,
    ) -> Result<RawOutcome, SandboxError> {
        process::run(
            command,
            request.stdin.clone(),
            timeout,
            limit,
            &self.children,
        )
        .map_err(|error| SandboxError::Failed {
            reason: format!("进程执行失败：{error}"),
        })
    }
}

impl SandboxRunner for Runner {
    fn exec(
        &self,
        request: &ExecRequest,
        policy: &SandboxPolicy,
    ) -> Result<ExecOutcome, SandboxError> {
        let started = Instant::now();
        let timeout = self.settings.effective_timeout(request.timeout);
        let limit = self.settings.effective_output_limit(request.output_limit);

        let spec = LaunchSpec {
            program: process::resolve_program(&request.program, &request.env, &request.cwd),
            args: request.args.clone(),
            cwd: request.cwd.clone(),
            env: request.env.clone(),
        };

        // 全权模式：调用方显式选择不隔离。不是"后端缺失"，所以照常执行。
        if policy.mode == SandboxMode::DangerFullAccess {
            let command = process::command(&spec);
            let raw = self.run(command, request, timeout, limit)?;

            return Ok(finish(raw, "direct", Enforcement::Full, started));
        }

        match self.backend {
            Backend::None => Ok(unavailable(&self.note, started)),

            Backend::Bwrap => {
                let command = bwrap::command(&spec, policy);
                let raw = self.run(command, request, timeout, limit)?;

                Ok(finish(raw, bwrap::NAME, self.enforcement, started))
            }

            Backend::Landlock => {
                #[cfg(target_os = "linux")]
                {
                    let command = process::command(&spec);
                    let (command, _ruleset) = crate::sandbox::exec::landlock::prepare(
                        command, policy,
                    )
                    .map_err(|reason| SandboxError::Failed {
                        reason: format!("Landlock 未能装上：{reason}"),
                    })?;

                    // `_ruleset` 必须活到 spawn 之后：pre_exec 里还要用它的 fd
                    let raw = self.run(command, request, timeout, limit)?;

                    Ok(finish(
                        raw,
                        crate::sandbox::exec::landlock::NAME,
                        self.enforcement,
                        started,
                    ))
                }

                #[cfg(not(target_os = "linux"))]
                {
                    Ok(unavailable("Landlock 后端只在 Linux 上提供", started))
                }
            }

            Backend::Windows => Ok(unavailable(
                "Windows 受限令牌后端尚未落地（首版骨架）",
                started,
            )),
        }
    }

    fn capability(&self) -> RunnerCapability {
        RunnerCapability {
            backend: self.backend.name().to_string(),
            enforcement: self.enforcement,
            note: self.note.clone(),
        }
    }
}

/// 后端不可用：命令从未执行。
fn unavailable(reason: &str, started: Instant) -> ExecOutcome {
    ExecOutcome {
        status: ExecStatus::Unavailable {
            reason: reason.to_string(),
        },
        stdout: Vec::new(),
        stderr: Vec::new(),
        truncated: false,
        duration: started.elapsed(),
        backend: Backend::None.name().to_string(),
        enforcement: Enforcement::Partial,
    }
}

/// 原始结果 → 契约结果。
fn finish(
    raw: RawOutcome,
    backend: &str,
    enforcement: Enforcement,
    started: Instant,
) -> ExecOutcome {
    let status = if raw.timed_out {
        ExecStatus::TimedOut
    } else {
        exit_status(&raw.status)
    };

    ExecOutcome {
        status,
        stdout: raw.stdout.bytes,
        stderr: raw.stderr.bytes,
        truncated: raw.stdout.truncated || raw.stderr.truncated,
        duration: started.elapsed(),
        backend: backend.to_string(),
        enforcement,
    }
}

fn exit_status(status: &std::process::ExitStatus) -> ExecStatus {
    #[cfg(unix)]
    {
        use std::os::unix::process::ExitStatusExt;

        if let Some(signal) = status.signal() {
            return ExecStatus::Signaled(signal);
        }
    }

    match status.code() {
        Some(code) => ExecStatus::Exited(code),
        None => ExecStatus::Exited(-1),
    }
}
