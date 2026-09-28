//! Harness 可执行入口。
//!
//! 当前只完成模块装配与握手信息输出，真实职责在协议定型后补齐。

use harness_api::{MODULE_NAME, PROTOCOL_VERSION};

fn main() {
    println!("harness-core 已就绪：api={MODULE_NAME} protocol=v{PROTOCOL_VERSION}");
}
