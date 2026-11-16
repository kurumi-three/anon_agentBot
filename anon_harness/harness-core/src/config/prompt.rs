//! `prompt` 段：系统提示的选择项。
//!
//! 提示由宿主动态组装（实现见 `crate::prompt`），配置只决定**选哪个 agent 包**。
//! 规则正文、槽位顺序与拼接方式不归用户配置 —— 那是代码里的纪律，
//! 配置能改的就只有「用哪份 agent 级规则」。

use serde::{Deserialize, Serialize};

use super::error::Problem;

/// `prompt` 段。
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", default)]
pub struct Prompt {
    /// agent 级包的 name（对应 `~/.harness/agents/<name>.md`）。
    ///
    /// 不配时读 `HARNESS_AGENT`；两者都没有（或都是空串）就用 `agents/default.md`。
    /// 只在启动时解析一次：运行期该值由 `harness:prompt` 持有。
    pub agent: Option<String>,
}

impl Prompt {
    /// 形状级校验（不碰文件系统）。
    ///
    /// 包名规则与文件加载同源（[`crate::pack::valid_name`]）：配置里写一个永远不会
    /// 命中的名字，等于悄悄退回 `default` —— 那正是要在启动时报出来的错。
    pub fn validate(&self) -> Vec<Problem> {
        let mut problems = Vec::new();

        if let Some(name) = &self.agent
            && !name.trim().is_empty()
            && !crate::pack::valid_name(name.trim())
        {
            problems.push(Problem::new(
                "prompt",
                "agent",
                format!(
                    "包名「{name}」非法：只允许 ASCII 字母、数字、下划线与连字符，\
                     且不超过 {} 字节",
                    crate::pack::MAX_NAME_LEN
                ),
            ));
        }

        problems
    }
}
