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

use std::path::PathBuf;
use std::process::ExitCode;

use futures::StreamExt;
use harness_api::compaction::{TokenBudget, WindowState};
use harness_api::{ChatProvider, ChatRequest, Message, ReasoningEffort, StreamChunk, ToolSpec};
use tokio_util::sync::CancellationToken;

use harness_core::context::ContextCollector;
use harness_core::provider::deepseek;

/// 模型没声明窗口时的兜底值。
const DEFAULT_CONTEXT_WINDOW: u32 = 1_048_576;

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
    /// 采集上下文用的工作区根目录；缺省用当前目录。
    workspace: Option<PathBuf>,
}

impl Default for Args {
    fn default() -> Self {
        Self {
            prompt: String::new(),
            model: "deepseek-flash".to_string(),
            thinking: ReasoningEffort::Low,
            tools: true,
            workspace: None,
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
            "--workspace" => {
                let value = iter.next().ok_or("--workspace 需要一个取值")?;
                args.workspace = Some(PathBuf::from(value));
            }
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
    "用法：harness-core [--model <名字>] [--thinking off|low|high|max] [--no-tools] [--workspace <目录>] <问题>"
        .to_string()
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
    let provider = deepseek::provider(api_key)
        .map_err(|err| format!("初始化提供方失败 [{}]：{err}", err.code()))?;

    let workspace = args
        .workspace
        .clone()
        .or_else(|| std::env::current_dir().ok())
        .unwrap_or_else(|| PathBuf::from("."));

    let collector = ContextCollector::with_defaults(Some(workspace));
    let bundle = collector.collect();

    eprintln!(
        "→ 上下文来源：{}（{} 片段 / {} 字符）",
        collector.source_names().join("、"),
        bundle.len(),
        bundle.char_count()
    );

    let mut request = ChatRequest::new(
        args.model.clone(),
        vec![
            Message::system(system_prompt(bundle.render())),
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

    let mut window = WindowState::new(TokenBudget::from_model(
        provider
            .models()
            .iter()
            .find(|spec| spec.id == args.model)
            .map(|spec| spec.context_window),
        DEFAULT_CONTEXT_WINDOW,
    ));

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
                window.observe(usage);

                eprintln!(
                    "\n[用量] 输入 {}（命中缓存 {} / 未命中 {}）/ 输出 {}（推理 {}）/ 合计 {}",
                    usage.prompt_tokens,
                    usage.cached_tokens,
                    usage.cache_miss_tokens,
                    usage.completion_tokens,
                    usage.reasoning_tokens,
                    usage.total_tokens
                );
                eprintln!(
                    "[窗口] 占用 {:.1}%（{} / {}），剩余 {}",
                    window.pressure() * 100.0,
                    window.last_prompt_tokens(),
                    window.budget().input_limit(),
                    window.remaining()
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

/// 把注入上下文拼进系统提示词。
fn system_prompt(context: Option<String>) -> String {
    let mut text = String::from("你是 PersonAI 助手，回答简洁准确。");

    if let Some(context) = context {
        text.push_str("\n\n# 环境上下文\n\n");
        text.push_str(&context);
    }

    text
}

/// Ctrl+C 触发取消，让适配器尽快断开连接。
fn spawn_cancel_on_interrupt(cancel: CancellationToken) {
    tokio::spawn(async move {
        if tokio::signal::ctrl_c().await.is_ok() {
            cancel.cancel();
        }
    });
}
