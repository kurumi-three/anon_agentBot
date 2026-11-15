//! 宿主内置工具：开箱可用的文件读写与包激活。
//!
//! `read_file` / `write_file` 都走 `harness:fs`（围栏、审计、读拒绝名单都在那里），
//! 不直接碰 `std::fs`；`use_pack` 只读包目录，不碰文件与进程。
//! 行为对齐 dsh 的 `read` / `write` 工具：`read_file` 一次只回一个带行号的窗口，
//! `write_file` 整体覆盖并回一条确认信封；两者都受 `SandboxPolicy` 约束。

pub mod read_file;
pub mod use_pack;
pub mod write_file;

mod support;
