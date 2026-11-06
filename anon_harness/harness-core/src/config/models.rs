//! `models` 段：能力槽位 → 模型后端配置。

use std::collections::BTreeMap;
use std::path::PathBuf;

use serde::{Deserialize, Serialize};

use super::error::Problem;

/// 一条模型后端的配置。
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ModelEntry {
    /// 提供商名字（`Provider::kind`），如 `"deepseek"` / `"llama"`。
    pub kind: String,
    /// 权重与模型自带的配置文件所在目录。
    ///
    /// **远端后端（HTTP）没有目录，可以不写** —— 所以是可选的：
    /// 需要目录的后端会在装载时自己报"缺 dir"，而不是让所有后端都被迫填一个无意义的路径。
    #[serde(default)]
    pub dir: Option<PathBuf>,
    /// 该提供商自己的参数，由它自己解释成强类型；缺省视为全用默认值。
    #[serde(default)]
    pub params: serde_json::Value,
}

/// `models` 段：槽位名 → 后端配置。
///
/// 槽位名**不在这一层收窄**：合法槽位是装配器的知识（`provider::assemble` 的 `SLOTS`），
/// 写错的槽位由装配器报 `UnknownSlot` 并出现在启动报告里。这里只拦不合法的**形状**。
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
#[serde(transparent)]
pub struct Models(pub BTreeMap<String, ModelEntry>);

impl Models {
    /// 形状级校验（不碰文件系统）。
    pub fn validate(&self) -> Vec<Problem> {
        let mut problems = Vec::new();

        for (slot, entry) in self.0.iter() {
            if slot.trim().is_empty() {
                problems.push(Problem::new("models", "<空槽位名>", "槽位名不能为空"));
            }

            if entry.kind.trim().is_empty() {
                problems.push(Problem::new(
                    "models",
                    format!("{slot}.kind"),
                    "kind 不能为空：每个槽位都要写明提供商名",
                ));
            }

            if matches!(&entry.dir, Some(dir) if dir.as_os_str().is_empty()) {
                problems.push(Problem::new(
                    "models",
                    format!("{slot}.dir"),
                    "dir 不能是空路径；不需要目录就整条省掉",
                ));
            }
        }

        problems
    }
}
