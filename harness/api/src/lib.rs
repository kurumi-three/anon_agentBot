//! Harness 对外契约层。
//!
//! 主模块（Python 桌宠助手）与 harness 之间的交互方式尚未定型，
//! 这里只固定模块边界与握手信息，具体协议在确定后于本 crate 展开。

/// 模块标识，供宿主在启动握手时确认 harness 可用。
pub const MODULE_NAME: &str = "harness-api";

/// 宿主与 harness 之间的协议版本，协议定型前保持 0。
pub const PROTOCOL_VERSION: u32 = 0;
