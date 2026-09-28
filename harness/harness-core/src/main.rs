//! Harness 可执行入口：模型层的命令行验证工具。
//!
//! 目前只用来打通"发一次真实流式请求"这条链路，agent loop、工具执行与会话尚未实现。
//!
//! ```text
//! DEEPSEEK_API_KEY=sk-xxx cargo run -p harness-core -- "你好"
//! DEEPSEEK_API_KEY=sk-xxx cargo run -p harness-core -- --thinking off --no-tools "你好"
//! ```
//!
//! 推理内容写到 stderr，正文写到 stdout，因此 `... > answer.txt` 只留下答案。

use std::process::ExitCode;

use futures::StreamExt;
use harness_api::providers::OpenAiCompatProvider;
use harness_api::{ChatProvider, ChatRequest, Message, ReasoningEffort, StreamChunk, ToolSpec};
use tokio_util::sync::CancellationToken;

/// 演示用的工具声明：验证工具调用链路，本入口不执行它。
const DEMO_TOOL_NAME: &str = "get_current_time";

fn demo_tool() -> ToolSpec {
    ToolSpec::new(
        DEMO_TOOL_NAME,
        "获取当前的本地时间，返回 ISO 8601 字符串。",
        serde_json::json!({
            "type": "object",
            "properties": {
                "timezone": {
                    "type": "string",
                    "description": "IANA 时区名，例如 Asia/Shanghai"
                }
            },
            "required": []
        }),
    )
}

/// 命令行参数。
#[derive(Debug)]
struct Args {
    prompt: String,
    model: String,
    thinking: ReasoningEffort,
    tools: bool,
}

impl Default for Args {
    fn default() -> Self {
        Self {
            prompt: String::new(),
            model: "deepseek-flash".to_string(),
            thinking: ReasoningEffort::Low,
            tools: true,
        }
    }
}

fn parse_args(argv: impl IntoIterator<Item = String>) -> Result<Args, String> {
    let mut args = Args::default();
    let mut prompt_parts: Vec<String> = Vec::new();
    let mut iter = argv.into_iter();

    while let Some(arg) = iter.next() {
        match arg.as_str() {
            "--model" => args.model = iter.next().ok_or("--model 需要一个取值")?,
            "--thinking" => {
                let value = iter.next().ok_or("--thinking 需要一个取值")?;
                args.thinking = parse_thinking(&value)?;
            }
            "--no-tools" => args.tools = false,
            "--help" | "-h" => return Err(usage()),
            other => prompt_parts.push(other.to_string()),
        }
    }

    if prompt_parts.is_empty() {
        return Err(usage());
    }

    args.prompt = prompt_parts.join(" ");
    Ok(args)
}

fn parse_thinking(value: &str) -> Result<ReasoningEffort, String> {
    match value {
        "off" => Ok(ReasoningEffort::Off),
        "low" => Ok(ReasoningEffort::Low),
        "high" => Ok(ReasoningEffort::High),
        "max" => Ok(ReasoningEffort::Max),
        other => Err(format!("未知的 thinking 档位：{other}（可用 off/low/high/max）")),
    }
}

fn usage() -> String {
    "用法：harness-core [--model <名字>] [--thinking off|low|high|max] [--no-tools] <问题>".to_string()
}

#[tokio::main]
async fn main() -> ExitCode {
    let args = match parse_args(std::env::args().skip(1)) {
        Ok(args) => args,
        Err(message) => {
            eprintln!("{message}");
            return ExitCode::from(2);
        }
    };

    let api_key = match std::env::var("DEEPSEEK_API_KEY") {
        Ok(key) if !key.trim().is_empty() => key,
        _ => {
            eprintln!("缺少 DEEPSEEK_API_KEY 环境变量");
            return ExitCode::FAILURE;
        }
    };

    match run(args, api_key).await {
        Ok(()) => ExitCode::SUCCESS,
        Err(message) => {
            eprintln!("\n{message}");
            ExitCode::FAILURE
        }
    }
}

async fn run(args: Args, api_key: String) -> Result<(), String> {
    let provider = OpenAiCompatProvider::deepseek(api_key)
        .map_err(|err| format!("初始化提供方失败 [{}]：{err}", err.code()))?;

    let mut request = ChatRequest::new(
        args.model.clone(),
        vec![
            Message::system("你是 PersonAI 助手，回答简洁准确。"),
            Message::user(args.prompt.clone()),
        ],
    )
    .with_reasoning_effort(args.thinking)
    .with_max_tokens(1024);

    if args.tools {
        request = request.with_tools(vec![demo_tool()]);
    }

    let cancel = CancellationToken::new();
    spawn_cancel_on_interrupt(cancel.clone());

    eprintln!(
        "→ {} @ {}（thinking={}{}）",
        args.model,
        provider.config().base_url,
        args.thinking.as_str(),
        if args.tools { "，带工具" } else { "" }
    );

    let mut stream = provider
        .stream(request, cancel)
        .await
        .map_err(|err| format!("请求失败 [{}]：{err}", err.code()))?;

    let mut reasoning_open = false;

    while let Some(item) = stream.next().await {
        match item.map_err(|err| format!("流中断 [{}]：{err}", err.code()))? {
            StreamChunk::ReasoningDelta(text) => {
                if !reasoning_open {
                    eprint!("[思考] ");
                    reasoning_open = true;
                }

                eprint!("{text}");
            }
            StreamChunk::TextDelta(text) => {
                if reasoning_open {
                    eprintln!();
                    reasoning_open = false;
                }

                print!("{text}");
            }
            StreamChunk::ToolCallDelta {
                index,
                id,
                name,
                arguments,
            } => {
                if reasoning_open {
                    eprintln!();
                    reasoning_open = false;
                }

                eprintln!("[工具调用 #{index}] id={id:?} name={name:?} 参数片段={arguments:?}");
            }
            StreamChunk::Usage(usage) => {
                eprintln!(
                    "\n[用量] 输入 {}（缓存命中 {}）/ 输出 {} / 合计 {}",
                    usage.prompt_tokens,
                    usage.cached_tokens,
                    usage.completion_tokens,
                    usage.total_tokens
                );
            }
            StreamChunk::Finish(reason) => eprintln!("[结束] {}", reason.as_str()),
        }
    }

    if reasoning_open {
        eprintln!();
    }

    Ok(())
}

/// Ctrl+C 触发取消，让适配器尽快断开连接。
fn spawn_cancel_on_interrupt(cancel: CancellationToken) {
    tokio::spawn(async move {
        if tokio::signal::ctrl_c().await.is_ok() {
            cancel.cancel();
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    fn argv(items: &[&str]) -> Vec<String> {
        items.iter().map(|item| item.to_string()).collect()
    }

    #[test]
    fn parses_prompt_and_defaults() {
        let args = parse_args(argv(&["你好", "世界"])).unwrap();

        assert_eq!(args.prompt, "你好 世界");
        assert_eq!(args.model, "deepseek-flash");
        assert_eq!(args.thinking, ReasoningEffort::Low);
        assert!(args.tools);
    }

    #[test]
    fn parses_flags() {
        let args = parse_args(argv(&[
            "--model",
            "deepseek-v4-pro",
            "--thinking",
            "max",
            "--no-tools",
            "问题",
        ]))
        .unwrap();

        assert_eq!(args.model, "deepseek-v4-pro");
        assert_eq!(args.thinking, ReasoningEffort::Max);
        assert!(!args.tools);
        assert_eq!(args.prompt, "问题");
    }

    #[test]
    fn rejects_unknown_thinking_level() {
        assert!(parse_args(argv(&["--thinking", "ultra", "问题"])).is_err());
    }

    #[test]
    fn requires_a_prompt() {
        assert!(parse_args(argv(&["--no-tools"])).is_err());
    }

    #[test]
    fn help_is_reported_as_usage() {
        let message = parse_args(argv(&["--help"])).unwrap_err();
        assert!(message.starts_with("用法："));
    }

    #[test]
    fn missing_flag_value_is_rejected() {
        assert!(parse_args(argv(&["--model"])).is_err());
    }
}
