//! `ask_user`：向用户提问，**同步等待**回答，把答案作为结果回到模型。
//!
//! 阻塞点不在工具、也不在对话循环，而在界面自己的监听器里：工具只做两件事 ——
//! 发出 [`QuestionRequested`] 事件、`emit` 返回后读答案。没有监听器 = 没有界面应答，
//! 工具立即失败，不会悬挂（对齐事件总线的降级纪律）。
//!
//! 边界纪律：只读交互，不碰文件与进程，不进授权名单；用户跳过不终止轮，
//! 失败原因作为工具结果回到模型，由它改道。

use harness_api::event::Cancellable;
use harness_api::event::agent::{Answer, QuestionOption, QuestionRequested};
use harness_api::tool::{Tool, ToolContext, ToolOutcome};
use serde::Deserialize;

use super::support;

/// 模型可见名。
pub const NAME: &str = "ask_user";

/// 候选上限：弹窗一屏放得下的量，也拦住模型一次抛出几十个选项。
const MAX_OPTIONS: usize = 8;

/// 内置工具实例（登记进 `harness:tool`）。
pub static TOOL: AskUser = AskUser;

/// 向用户提问的工具。
pub struct AskUser;

#[derive(Debug, Deserialize)]
struct Args {
    /// 问题正文。
    question: String,
    /// 短标题。
    #[serde(default)]
    header: Option<String>,
    /// 候选答案。
    #[serde(default)]
    options: Vec<OptionArg>,
    /// 是否多选。
    #[serde(default)]
    multi: bool,
}

#[derive(Debug, Deserialize)]
struct OptionArg {
    /// 候选文本。
    label: String,
    /// 补充说明。
    #[serde(default)]
    description: Option<String>,
}

impl Tool for AskUser {
    fn name(&self) -> &'static str {
        NAME
    }

    fn description(&self) -> &'static str {
        "向用户提问并等待回答。适合需要用户拍板、在几个方案里选一个、或询问缺失信息时使用；\
         一次只问一个明确的问题。用户回答前本次调用会一直等待，回答会作为工具结果回到你这里。"
    }

    fn parameters(&self) -> &'static str {
        r#"{"type":"object","properties":{"question":{"type":"string","description":"要向用户提出的问题。一到两句话，不要复述背景"},"header":{"type":"string","description":"可选的短标题（不超过 12 个字符），显示在提问弹窗的标题栏"},"options":{"type":"array","description":"候选答案（最多 8 个）。给出候选时用户可以用方向键或数字选择；不提供则变成自由输入","items":{"type":"object","properties":{"label":{"type":"string","description":"候选文本，模型看到的就是它"},"description":{"type":"string","description":"可选的补充说明，界面上以灰色显示在候选后面"}},"required":["label"]}},"multi":{"type":"boolean","description":"是否允许一次选中多个候选（默认 false）"}},"required":["question"]}"#
    }

    fn execute(&self, arguments: &str, context: &ToolContext) -> ToolOutcome {
        match self.run(arguments, context) {
            Ok(outcome) => outcome,
            Err(error) => ToolOutcome::failed(error),
        }
    }
}

impl AskUser {
    fn run(&self, arguments: &str, context: &ToolContext) -> Result<ToolOutcome, String> {
        let args: Args = support::parse_args(arguments)?;
        let text = args.question.trim();

        if text.is_empty() {
            return Err("question 不能为空".to_string());
        }

        if args.options.len() > MAX_OPTIONS {
            return Err(format!(
                "options 最多 {MAX_OPTIONS} 个（当前 {} 个），请减少候选项",
                args.options.len()
            ));
        }

        let mut options = Vec::with_capacity(args.options.len());

        for option in args.options {
            let label = option.label.trim().to_string();

            if label.is_empty() {
                return Err("options 里每一项都要有非空的 label".to_string());
            }

            options.push(QuestionOption {
                label,
                description: option
                    .description
                    .map(|description| description.trim().to_string())
                    .filter(|description| !description.is_empty()),
            });
        }

        let events = support::events()?;
        let mut question = QuestionRequested::new(
            context.turn,
            context.step,
            NAME,
            args.header.map(|header| header.trim().to_string()),
            text.to_string(),
            options,
            args.multi,
        );

        events.emit(&mut question);

        if question.is_cancelled() {
            return Ok(ToolOutcome::failed(format!(
                "用户取消了提问：{}",
                question.cancel_reason().unwrap_or("没有给出原因")
            )));
        }

        // 没有监听器 / 监听器放弃：界面没应答，不悬挂
        let Some(answer) = question.answer() else {
            return Ok(ToolOutcome::failed(
                "没有界面应答提问（当前运行方式不支持交互），请换个方式继续",
            ));
        };

        match render(answer) {
            Some(body) => Ok(ToolOutcome::ok(body)),
            None => Ok(ToolOutcome::failed("用户没有给出答案（跳过了提问）")),
        }
    }
}

/// 答案 → 模型可见正文；空答案返回 `None`。
fn render(answer: &Answer) -> Option<String> {
    let mut lines = Vec::new();

    if !answer.chosen.is_empty() {
        lines.push(format!("用户选择了：{}", answer.chosen.join("、")));
    }

    if let Some(text) = answer
        .text
        .as_deref()
        .map(str::trim)
        .filter(|text| !text.is_empty())
    {
        lines.push(format!("用户回答：{text}"));
    }

    if lines.is_empty() {
        return None;
    }

    Some(lines.join("\n"))
}
