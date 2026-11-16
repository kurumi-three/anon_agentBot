//! 模板生成：形状来自各段的 `Default`，不再手写 JSON。
//!
//! 手写 JS字面量会与结构体漂移（历史上 `workspace` 的默认值就对不上），所以这里
//! 直接把 [`AppConfig::default()`] 序列化出来，只额外加一条给人看的 `$comment`。

use serde_json::Value;

use super::AppConfig;

/// 模板顶部的整体说明。
const COMMENT: &str = "harness 配置。version 是配置格式版本（当前 1，宿主拒绝比它新的文件）；models 的键是能力槽位（llm 生成 / decision 判别 / embedding 向量），值是 kind + dir + params；sandbox 是文件围栏与程序执行；prompt.agent 选 ~/.harness/agents/ 下的 agent 包（留空则读 HARNESS_AGENT，再没有就用 default）。密钥走环境变量，不要写进本文件。改完重启宿主生效。";

/// 生成首次运行要落盘的配置模板（缩进 JSON + 末尾换行）。
pub fn render() -> String {
    let mut root = match serde_json::to_value(AppConfig::default()) {
        Ok(Value::Object(root)) => root,
        _ => unreachable!("配置根永远是对象"),
    };

    root.insert("$comment".to_string(), Value::from(COMMENT));

    let mut text = serde_json::to_string_pretty(&root).expect("配置模板必须能序列化");
    text.push('\n');
    text
}
