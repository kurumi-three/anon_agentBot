//! 内置上下文来源。
//!
//! 每个来源只管一件事：取时间、读工作区、读指令文件。它们都遵守同一条约定——
//! **读不到就不产出片段**，不抛错、不阻塞请求。

pub mod instructions;
pub mod time;
pub mod workspace;
