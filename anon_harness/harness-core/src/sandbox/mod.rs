//! 沙箱子系统：策略、文件能力与程序执行能力。
//!
//! 两条能力线共用同一份 [`SandboxPolicy`](harness_api::sandbox::SandboxPolicy) 与
//! [`writable_roots`](harness_api::sandbox::writable_roots)，不会约束到不同的根。

pub mod audit;
pub(crate) mod containment;
pub mod exec;
pub mod fs;
pub mod policy;

pub use audit::{AuditEntry, AuditOutcome, AuditSink};
pub use policy::{PolicyError, PolicyResolver};
