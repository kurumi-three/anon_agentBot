//! DeepSeek Chat Completions 基础实现（api / core 分离）。
//!
//! - 契约在 `harness-api`：领域类型与上下文扩展接口；
//! - 实现在 `harness-core`：DeepSeek 客户端（`provider`）与上下文装配（`context`）；
//! - 本文件只做装配与展示。
//!
//! 一次会话要调的东西集中在 [`Config`]，改配置直接改 [`Config::default`]
//! 或在构造处覆盖字段；API Key 从环境变量 `DEEPSEEK_API_KEY` 读取。
//!
//! ```text
//! DEEPSEEK_API_KEY=sk-xxx cargo run -p harness-core
//! ```
//!
//! 推理内容写 stderr、正文写 stdout。

use std::io::Write;
use std::process::ExitCode;
use std::sync::Arc;

use harness_api::{ContextService, Services, Tool};
use harness_core::context::{DefaultContext, sources};
use harness_core::provider::{
    self, ChatRequest, ReasoningEffort, ResponseFormat, StreamEvent, StreamOptions, Thinking,
    ThinkingType, ToolChoice,
};
use serde_json::json;

/// API Key 的环境变量名。
const API_KEY_ENV: &str = "DEEPSEEK_API_KEY";

/// 一次会话最多几轮（含工具回填后的续问）。
const MAX_TURNS: usize = 8;

// ============================== 配置 ==============================

/// 一次会话的可调项。
///
/// 字段对应官方文档的请求参数；`None` 表示不发送该字段、由服务端取默认值。
#[derive(Debug, Clone)]
struct Config {
    /// 模型 ID：`deepseek-flash` / `deepseek-v4-pro`。
    model: String,
    /// 固定系统消息；`None` 则不发送。
    system_prompt: Option<String>,
    /// 用户消息。
    prompt: String,
    /// 思考模式开关；`None` 用服务端默认（enabled）。
    thinking: Option<ThinkingType>,
    /// 思考强度；`None` 用服务端默认（high）。
    reasoning_effort: Option<ReasoningEffort>,
    /// 最大生成 token，取值 1..=393216。
    max_tokens: Option<u32>,
    /// 采样温度，0..=2；思考模式下不生效。
    temperature: Option<f32>,
    /// 核采样，仅思考模式生效。
    top_p: Option<f32>,
    /// 停止词，最多 16 个。
    stop: Vec<String>,
    /// 业务侧用户标识，用于 KVCache 与调度隔离。
    user_id: Option<String>,
    /// 输出格式；`json_object` 时提示词必须包含 "json" 字样。
    response_format: ResponseFormat,
    /// 工具选择策略；`None` 用服务端默认（有工具时 auto）。
    tool_choice: Option<ToolChoice>,
    /// 是否注册演示工具。
    with_demo_tool: bool,
}

impl Default for Config {
    fn default() -> Self {
        Self {
            model: provider::MODELS[0].to_string(),
            system_prompt: Some("你是 PersonAI 助手，回答简洁准确。".to_string()),
            prompt: "现在几点了？顺便说下你在哪个工作区。".to_string(),
            thinking: None,
            reasoning_effort: None,
            max_tokens: None,
            temperature: None,
            top_p: None,
            stop: Vec::new(),
            user_id: None,
            response_format: ResponseFormat::default(),
            tool_choice: None,
            with_demo_tool: true,
        }
    }
}

impl Config {
    /// 用当前上下文服务组装请求体。
    fn to_request(&self, context: &dyn ContextService) -> ChatRequest {
        ChatRequest {
            model: self.model.clone(),
            messages: context.build_messages(),
            stream: true,
            stream_options: Some(StreamOptions {
                include_usage: true,
            }),
            thinking: self.thinking.map(|kind| Thinking { kind }),
            reasoning_effort: self.reasoning_effort,
            max_tokens: self.max_tokens,
            response_format: Some(self.response_format),
            stop: (!self.stop.is_empty()).then(|| self.stop.clone()),
            temperature: self.temperature,
            top_p: self.top_p,
            tools: context.tools(),
            tool_choice: self.tool_choice.map(|choice| json!(choice)),
            logprobs: None,
            top_logprobs: None,
            user_id: self.user_id.clone(),
        }
    }
}

/// 演示工具：只声明，执行在 [`execute_tool`]。
fn demo_tool() -> Tool {
    Tool::function(
        "get_current_time",
        "获取当前的本地时间（Unix 秒时间戳）。",
        Some(json!({
            "type": "object",
            "properties": {
                "timezone": {
                    "type": "string",
                    "description": "IANA 时区名，例如 Asia/Shanghai"
                }
            }
        })),
    )
}

/// 本地执行工具；真实项目里这里分派到各能力的实现。
fn execute_tool(call: &harness_api::ToolCall) -> String {
    match call.name() {
        "get_current_time" => {
            let seconds = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|elapsed| elapsed.as_secs())
                .unwrap_or_default();

            json!({ "unix_seconds": seconds }).to_string()
        }
        other => json!({ "error": format!("未知工具：{other}") }).to_string(),
    }
}

// ============================== 装配 ==============================

/// 装配服务：注册默认上下文服务，并给它挂上来源与工具。
///
/// 装配期用具体类型（能调 `register_*`），注册后对上层只暴露 `dyn ContextService`。
fn build_services(config: &Config) -> Services {
    let mut context = match config.system_prompt.as_ref() {
        Some(system) => DefaultContext::with_system(system.clone()),
        None => DefaultContext::new(),
    };

    // 来源以插件形式挂上，构建消息时统一采集
    context.register_source(sources::TimeSource::new());

    if let Ok(root) = std::env::current_dir() {
        context.register_source(sources::InstructionsSource::new(root.clone()));
        context.register_source(sources::WorkspaceSource::new(root));
    }

    if config.with_demo_tool {
        context.register_tool(demo_tool());
    }

    context.refresh();
    eprintln!(
        "  来源：{}（{} 片段）｜工具：{}",
        context.source_names().join("、"),
        context.fragment_count(),
        context.tool_names().join("、")
    );

    let mut services = Services::new();
    services.set::<dyn ContextService>(Arc::new(context));
    services
}


// ============================== 主流程 ==============================

#[tokio::main]
async fn main() -> ExitCode {
    let config = Config::default();

    let api_key = match std::env::var(API_KEY_ENV) {
        Ok(key) if !key.trim().is_empty() => key,
        _ => {
            eprintln!("缺少 {API_KEY_ENV} 环境变量");
            return ExitCode::FAILURE;
        }
    };

    match run(&config, api_key).await {
        Ok(()) => ExitCode::SUCCESS,
        Err(message) => {
            eprintln!("\n{message}");
            ExitCode::FAILURE
        }
    }
}

/// 上下文驱动的多轮流程：刷新来源 → 请求 → 拼回上下文 → 执行工具 → 续问。
async fn run(config: &Config, api_key: String) -> Result<(), String> {
    let client = provider::build_client()?;
    let services = build_services(config);
    let context = services.get::<dyn ContextService>().map_err(|err| err.to_string())?;

    eprintln!(
        "→ {} @ {}{}",
        config.model,
        provider::BASE_URL,
        provider::CHAT_PATH
    );

    context.push_user(config.prompt.clone());

    for round in 1..=MAX_TURNS {
        // 消息由服务组装：来源会在这一步重新采集，时间等信息每轮都是最新的
        let request = config.to_request(context.as_ref());
        eprintln!("--- 第 {round} 轮：{} 条消息 ---", request.messages.len());

        let turn = provider::stream_chat(&client, request, &api_key, print_event).await?;

        let wants_tools = turn.wants_tools();
        let calls = turn.tool_calls()?;

        context.push_assistant(
            turn.content().to_string(),
            Some(turn.reasoning().to_string()),
            calls.clone(),
        );

        if !wants_tools {
            return Ok(());
        }

        for call in &calls {
            let output = execute_tool(call);
            eprintln!("[执行] {}({}) → {output}", call.name(), call.arguments());

            if !context.push_tool_result(&call.id, output) {
                return Err(format!("工具结果找不到对应的调用：{}", call.id));
            }
        }
    }

    Err(format!("达到最大轮数 {MAX_TURNS}，停止"))
}

/// 流式事件的展示：正文走 stdout，其余走 stderr。
fn print_event(event: StreamEvent) {
    match event {
        StreamEvent::Reasoning(text) => eprint!("{text}"),
        StreamEvent::Content(text) => {
            print!("{text}");
            // 立刻刷出，保证流式观感
            let _ = std::io::stdout().flush();
        }
        StreamEvent::Finish(reason) => {
            println!();
            eprintln!("[结束] {reason}");
        }
        StreamEvent::Usage(usage) => {
            eprintln!(
                "[用量] 输入 {}（命中缓存 {} / 未命中 {}）/ 输出 {}（推理 {}）/ 合计 {}",
                usage.prompt_tokens,
                usage.cached(),
                usage.missed(),
                usage.completion_tokens,
                usage.reasoning(),
                usage.total_tokens
            );
        }
    }
}
