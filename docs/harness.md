# harness 模块（Rust）

`harness/` 是与主模块并列的独立模块，用 Rust 编写，按 cargo workspace 组织。
目标是做成一套自己的 agent harness（对标 DeepSeek Harness 的精简实现），
它不导入 `personai/` 的源码，主模块也不导入它的源码；两个模块各自构建、各自发布产物。

## 目录结构

```text
harness/
  Cargo.toml            workspace 清单（虚拟清单，不产出根包）
  Cargo.lock            workspace 统一锁文件
  harness-api/          契约层：只有抽象，不依赖 HTTP/TLS/运行时
    src/lib.rs            公共导出与模块标识
    src/provider/mod.rs   ChatProvider trait、ChatRequest、ModelSpec、ProviderRegistry
    src/message.rs        消息与角色
    src/tool.rs           工具声明、工具调用与结果
    src/stream.rs         流式分片词汇与用量
    src/error.rs          提供方无关的失败分类
    src/assembler.rs      分片 → 完整回合的增量组装（协议无关）
    src/context/mod.rs    上下文注入契约：ContextSource / ContextSection / ContextBundle
    src/compaction/mod.rs 窗口预算：TokenBudget / WindowState（基于服务端 usage）
  harness-core/         实现层：依赖契约，反向不成立（lib + 薄 bin）
    src/lib.rs            实现层出口：pub mod provider
    src/main.rs           命令行入口，只做参数解析与调用
    src/provider/mod.rs   实现层入口与模块划分说明
    src/provider/sse.rs   SSE 分帧（传输协议，与提供方平级）
    src/provider/openai/
      mod.rs              OpenAI 兼容适配器本体
      wire.rs             线格式（请求 / 流式帧 / 错误信封）
      translate.rs        契约类型 ↔ 线格式
    src/provider/deepseek.rs  DeepSeek 预设（复用 openai/）
    src/context/mod.rs        上下文采集器（ContextCollector）
    src/context/sources/      内置来源：time / workspace / instructions
  target/               统一构建产物（已忽略，不提交）
```

**分层边界**（`harness-api` 与 `harness-core` 都有 `provider` 模块，对称但职责不同）：

```text
harness-api/           harness-core/
  provider/   ──契约──▶  provider/
    ChatProvider trait      openai/   实现（含 wire / translate）
    ChatRequest             deepseek.rs 实现（复用 openai）
    ProviderRegistry        sse.rs    传输层解码
```

依赖表（`cargo tree` 可直接核对）：

| crate | 依赖 | 说明 |
| --- | --- | --- |
| `harness-api` | `async-trait`、`futures`、`serde_json`、`thiserror`、`tokio-util` | **没有 reqwest / serde / tokio 运行时**，纯契约 |
| `harness-core` | 上述之外加 `reqwest`、`serde`、`tokio` | HTTP、TLS、SSE 解析、并发收发都在这一侧 |

新增提供方的落地位置：契约不用动（除非要扩展分片词汇），只在 `harness-core/src/provider/` 下加一个模块；
若新提供方也说 OpenAI 兼容协议，则连实现都不用写，照 `deepseek.rs` 那样配一份 preset 即可。

约定：**子目录名与包名保持一致**（`harness-api/` ↔ `harness-api`），包名用小写 kebab-case。
新增 crate 时在根 `Cargo.toml` 的 `members` 中登记**目录名**，引用它的依赖写成
`包名 = { path = "../目录名" }` —— 左侧是包名、右侧是目录路径，改名时两者要分别对应。
子 crate 不单独声明 `Cargo.lock` 与 `target/`，两者一律由 workspace 统一管理。

## 当前进度

| 能力 | 状态 |
| --- | --- |
| 模型层：流式补全、工具调用解析、推理内容、用量、错误分类、取消 | **已完成**，已跑通真实请求（含工具调用往返链路） |
| 上下文注入：时间 / 工作区 / 项目指令，按优先级裁剪 | **已完成** |
| 窗口管理：TokenBudget 与 WindowState（依据服务端 usage） | **已完成**（压缩策略未实现） |
| agent loop（多轮工具执行、审批钩子） | 未开始 |
| 会话与消息持久化 | 未开始 |
| 与主模块的交互契约 | 未定型 |

## 构建与运行

```bash
# 构建（在仓库根执行）
cargo build --manifest-path harness/Cargo.toml

# 跑一次真实请求（推理内容走 stderr，正文走 stdout）
DEEPSEEK_API_KEY=sk-xxx cargo run --manifest-path harness/Cargo.toml -p harness-core -- "你好"
DEEPSEEK_API_KEY=sk-xxx cargo run --manifest-path harness/Cargo.toml -p harness-core -- \
    --thinking off --no-tools "你好"
DEEPSEEK_API_KEY=sk-xxx cargo run --manifest-path harness/Cargo.toml -p harness-core -- \
    --model deepseek-v4-pro --thinking max "查一下现在几点了"
```

参数：`--model <名字>`、`--thinking off|low|high|max`、`--no-tools`、`--workspace <目录>`。
需要在 IDE 中单独打开时直接打开 `harness/Cargo.toml` 即可；仓库根的项目已注册该 workspace。

## 模型层设计

**逻辑约定与提供方无关，适配器拥有协议**（这条来自 DeepSeek Harness 的设计基线）：

| 层 | 位置 | 职责 |
| --- | --- | --- |
| 领域类型 | `harness-api`：`message.rs`、`tool.rs`、`stream.rs` | 消息、工具、分片词汇，不含任何协议字段 |
| 契约 | `harness-api/provider/mod.rs` | `ChatProvider` trait（`stream`/`complete`）、`ChatRequest`、`ProviderRegistry` |
| 组装 | `harness-api/assembler.rs` | 拼接文本、按 `index` 合并工具参数、收集用量（协议无关） |
| 适配器 | `harness-core/provider/openai/` | 只做翻译：请求体投影、SSE 帧投影、错误映射 |
| 传输 | `harness-core/provider/sse.rs` | SSE 分帧，不认识任何提供方 |
| 预设 | `harness-core/provider/deepseek.rs` | 固定端点、现役模型与 thinking 参数风格 |

两条硬约束（上层可以依赖它们）：

1. **分片顺序**：`Usage` 必定先于 `Finish`，`Finish` 之后不再有任何分片；
2. **工具参数保持原始 JSON 字符串**，流出期间不解析（解析失败也只是字符串，由上层决定怎么办）。

失败分类固定为 `AUTH` / `QUOTA` / `RATE_LIMIT` / `CONTEXT_WINDOW_EXCEEDED` / `INVALID_REQUEST` /
`SERVER` / `TRANSPORT` / `ABORTED` / `TIMEOUT` / `MALFORMED_RESPONSE` / `STREAM_CLOSED` /
`EMPTY_RESPONSE`，`ProviderError::is_retryable()` 标出其中可重试的几类。

**接入新提供方**：实现 `ChatProvider`（把自家协议翻译成 `StreamChunk`），用 `ProviderRegistry::register` 注册即可；
若只是另一个 OpenAI 兼容端点，直接用 `OpenAiConfig::new(base_url)` 配置，无需新代码。

## 上下文管理

分成两个子模块，对齐 DeepSeek Harness 的 `context/` 与 `compaction/` 划分：

| 子模块 | 管什么 | 契约 | 实现 |
| --- | --- | --- | --- |
| `context` | **注入什么**：时间、工作区、项目指令 | `ContextSource` / `ContextSection` / `ContextBundle` | `core/context/`（采集器 + 三个内置来源） |
| `compaction` | **窗口还装不装得下**：预算与压力判断 | `TokenBudget` / `WindowState` | 暂无需实现（纯计算） |

**注入**：来源实现 `ContextSource`，一次采集得到若干 `ContextSection`；
`ContextBundle` 负责渲染与**按优先级裁剪**（预算不足时先丢 `Priority::Low`，片段顺序不变）。
采集失败一律跳过——拿不到某段上下文不该让整次请求失败。

**计量**：token 数只有一个权威来源，即服务端返回的 `usage`，**不做本地估算、不引入 tokenizer**。
`Usage` 完整对应 DeepSeek 的字段（`prompt_tokens`、命中/未命中缓存、`completion_tokens`、
`completion_tokens_details.reasoning_tokens`）；`WindowState::observe` 累计真实用量并给出
窗口占用率、剩余预算与是否需要压缩。

**压缩**：本版只判断压力，不做压缩动作。真要做时的落点是 `WindowState::needs_compaction()`
的调用方；任何压缩都必须保证不拆散 `assistant.tool_calls` 与其对应的 `tool` 结果。

## DeepSeek 适配要点（实测确认）

| 项 | 事实 | 对实现的影响 |
| --- | --- | --- |
| 现役模型 | `deepseek-flash`、`deepseek-v4-pro`（上下文 1,048,576 / 最大输出 393,216） | 适配器只声明这两个；`deepseek-chat`、`deepseek-reasoner` 已于 2026-07-24 停止提供，请求旧名虽仍返回 200 但会被改写 |
| thinking | 默认**开启**（档位 high）；开关 `{"thinking":{"type":"enabled"｜"disabled"}}`，档位 `reasoning_effort: low｜high｜max` | `ReasoningEffort::Off` 映射为 `disabled`，其余映射为 `enabled` + 档位 |
| 推理内容 | `delta.reasoning_content` 与 `content` 同级 | 独立分片 `StreamChunk::ReasoningDelta` |
| **回传要求** | 带 `tools` 的助手消息**必须**把 `reasoning_content` 原样回传，否则 400 `Missing reasoning_content field ...` | `Message::reasoning` 字段 + 配置项 `send_reasoning_content`（DeepSeek 预设开启，其他端点默认关闭） |
| 用量 | 附在**最后一个内容帧**上，没有独立的 usage 帧 | 同一帧内按「内容 → usage → finish」拆分片 |
| 保活 | 流为空闲时会收到 SSE 注释行 `: keep-alive` | SSE 解码器忽略 `:` 开头的行 |
| 流式工具调用 | 首帧带 `id`/`name`，后续帧只有 `index` 与 `arguments` 片段 | 按 `index` 累积字符串，末尾整体解析 |
| 超时 | 长回答可能持续数分钟 | 用 `read_timeout`（帧间空闲超时），**不要**用整体请求超时 |
| 并发 | 账号级 flash 2500 / v4-pro 500，超限 429 | `RATE_LIMIT` 归入可重试 |

## 与主模块的边界

| 事项 | 现状 |
| --- | --- |
| 通信方式 | **待定**（候选：子进程 stdio JSON-RPC、本地 HTTP、原生扩展） |
| 契约位置 | `harness-api/src/lib.rs` 的 `MODULE_NAME` / `PROTOCOL_VERSION`（当前为 `0`） |
| 启动方式 | 待定，主模块暂不在启动流程中拉起 harness |
| 当前耦合 | 无。两侧互不导入源码，可独立构建运行 |

契约定型时需要同步更新：本文件的边界表、`docs/project-structure.md` 的顶层模块表、
工作空间的 `info.md` 架构图与 `index.md` 同步规则。

## 命名区分

- `harness/`（本模块）：独立 Rust 模块。
- `personai/agent/harness.py`：主模块内的任务规格与控制子系统，与 Rust 模块无关。
- `docs/agent-harness-architecture.md`：主模块 Agent 任务体系的架构说明，同样与 Rust 模块无关。

## 验证

当前**没有自动化测试**，以真实请求为准（测试待后续统一安排）：

```bash
# 真实请求（两条最小用例，实测结果如下）
cargo run -p harness-core -- --thinking off --no-tools "只回答四个字：链路已通"
#   → 正文 "链路已通"；[用量] 输入 23 / 输出 3 / 合计 26；[结束] stop

cargo run -p harness-core -- --thinking low "查一下现在几点了"
#   → [思考] …（reasoning_content 流式到达）
#     [工具调用 #0] id=Some("call_00_…") name=Some("get_current_time") 参数片段=""
#     [工具调用 #0] id=None name=None 参数片段="{}"
#     [结束] tool_calls
```

调研依据：[Rust harness 库生态调研](harness-library-survey.md)（选型结论：自研编排层）、
DeepSeek API 实测记录（工作空间 `.workspace/deepseek-rust-research.md`）。
