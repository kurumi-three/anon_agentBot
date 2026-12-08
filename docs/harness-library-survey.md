# Rust AI agent harness 现成库调研（截至 2026-09-28）

> 调研对象：`anon_harness/`（cargo workspace，`harness-api` 契约层 + `harness-core` 可执行）能否基于现成开源库构建。
> 取证方式：crates.io API、GitHub REST API、`ungh.cc`（GitHub API 限流时的交叉校验）、仓库内 README/Cargo.toml 原文。
> 所有版本号/star/日期均为 2026-09-28 抓取值。本文是调研产物，不是产品文档，可移动或删除。

## 1. 对比表

| 候选 | crate / GitHub | 最新版本（发布日） | star | 最近推送 | 许可证 | 流式(SSE) | tool calling | 多 agent 编排 | 记忆/会话持久化 | MCP | 结论 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **rig** | [rig-core](https://crates.io/crates/rig-core) · [0xPlaygrounds/rig](https://github.com/0xPlaygrounds/rig) | 0.42.0（2026-08-17） | 8753 | 2026-09-28 | MIT | ✅ 多轮流式 | ✅ `Tool`/`DynamicTool` | ⚠️ 无内建编排，靠 agent-as-tool | ✅ `rig-memory`、`AgentRun` 可序列化状态机、`rig-cassette` 录制回放、10+ 向量库 | ⚠️ 0.42.0 经 `rig-agent` 的 optional `rmcp` feature（rmcp v2，native-only）；main 分支才拆出独立 `rig-rmcp`，crates.io 上仅有 0.0.0 占位（2026-09-21） | **直接依赖（管道层）** |
| **swiftide** | [swiftide-agents](https://crates.io/crates/swiftide-agents) · [bosun-ai/swiftide](https://github.com/bosun-ai/swiftide) | 0.32.1（2025-11-15） | 787 | 2026-09-28 | MIT | ✅ | ✅ `#[swiftide::tool]` | ⚠️ 经 tool 调 agent | ✅ `AgentContext`、可 pause/resume、持久化 state、Langfuse | ✅ `swiftide-agents` 有 `mcp` feature（MCP toolboxes） | **借鉴设计**（自称 agent harness，pre-1.0，距上次发版约 10.5 个月） |
| **llm-chain** | [llm-chain](https://crates.io/crates/llm-chain) · [sobelio/llm-chain](https://github.com/sobelio/llm-chain) | 0.13.0（2023-11-15） | 1602 | 2024-10-31 | MIT | ✅ | ⚠️ 前 function-calling 时代模式 | ❌ | ✅ Conversational chain | ❌ | **不适用**（近两年无提交/发版） |
| **langchain-rust** | [langchain-rust](https://crates.io/crates/langchain-rust) · [Abraxas-365/langchain-rust](https://github.com/Abraxas-365/langchain-rust) | 4.6.0（2024-10-06） | 1349 | 默认分支最后提交 2025-04-30 | MIT | ✅ | ✅ OpenAI 风格 + ReAct | ❌ | ✅ SimpleMemory、SQLite/Postgres | ❌ | **不适用**（发版停滞 ~2 年） |
| **kalosm** | [kalosm-language](https://crates.io/crates/kalosm-language) · [floneum/floneum](https://github.com/floneum/floneum) | kalosm 0.4.0（2025-02-09）/ kalosm-language 0.4.2（2025-07-29） | 2230 | 2026-09-28 | MIT/Apache-2.0 | ✅ | ⚠️ 未验证 | ❌ | ⚠️ RAG/向量 | ❌ | **不适用**（本地模型 + 结构化生成，非编排；docs.rs 在本机不可达，tool 能力未验证） |
| **tpt-ai-agents** | [tpt-solutions/tpt-ai-agents](https://github.com/tpt-solutions/tpt-ai-agents)（crates.io 基本未发布） | 未见有效发布：`tpt-tool-use-macros` 仅 0.0.0（2026-07-22）；`tpt-llm-client-core`/`tpt-agent-memory`/`tpt-agent-graph`/`tpt-eval-harness` NOT_FOUND | 0 | 2026-07-23 | Apache-2.0（GitHub）/ README 写 MIT OR Apache-2.0 | ⚠️ 设计有 | ⚠️ 设计有 | ⚠️ `tpt-agent-graph` 设计有 | ⚠️ 设计有 | ❌ 未提及 | **不适用**（仅两天活动、未发布） |
| **Srimi1/P-Agents** | [Srimi1/P-Agents](https://github.com/Srimi1/P-Agents)（无 crates.io） | 无发布 | 0 | 2026-09-21 | MIT | ✅ | ✅ 门控工具 | ✅ 子 agent/并行委派 | ✅ JSONL 会话 + `--resume` | ❌ | **仅借鉴设计**（"learning in public" 单人项目） |
| **AutoAgents** | [autoagents](https://crates.io/crates/autoagents) · [liquidos-ai/AutoAgents](https://github.com/liquidos-ai/AutoAgents) | 0.4.0（2026-07-08） | 761 | 2026-08-26 | MIT OR Apache-2.0 | ✅ | ✅ derive 宏 | ✅ actor + typed pub/sub + Environment | ✅ 可配置 memory | ✅ `examples/mcp/` | **直接依赖或借鉴**（自称"高层 agent harness 的底座"） |
| **adk-rust** | [adk-rust](https://crates.io/crates/adk-rust) · [zavora-ai/adk-rust](https://github.com/zavora-ai/adk-rust) | 2.2.0（2026-09-01） | 687 | 2026-09-27 | Apache-2.0（LICENSE 文本为准；GitHub 识别为 NOASSERTION） | ✅ SSE | ✅ 37+ crate 体系 | ✅ A2A/多 agent | ✅ `adk-session`（内存/SQL/Redis/Mongo/Firestore/Neo4j/Vertex） | ✅ MCP client + server（README 称基于 rmcp 3.1） | **借鉴为主，慎作骨架**（一个月 v2.0→v2.2 三连发，单公司主导） |
| **ai-agents（geminik23）** | [ai-agents](https://crates.io/crates/ai-agents) · [geminik23/ai-agents](https://github.com/geminik23/ai-agents) | 1.0.11（2026-09-27） | 38 | 2026-09-27 | Apache-2.0 | ✅ | ✅ 30 个内置工具 | ✅ spawn/router/pipeline/group chat/handoff | ✅ SQLite/Redis 快照、CompactingMemory | ✅ 可连任意 MCP server | **借鉴设计**（star 少但功能面最贴近"harness"） |
| **aisdk** | [aisdk](https://crates.io/crates/aisdk) · [lazy-hq/aisdk](https://github.com/lazy-hq/aisdk) | 0.5.2（2026-02-25） | 252 | 2026-08-08 | MIT | ✅ | ✅ `#[tool]` 宏 | ❌ | ❌ | ❌ | **借鉴/可选**（provider + tools 层，模仿 Vercel AI SDK） |
| **genai** | [genai](https://crates.io/crates/genai) · [jeremychone/rust-genai](https://github.com/jeremychone/rust-genai) | 0.6.5（2026-06-06）/ 0.7.0-rc.1（2026-09-27） | 896 | 2026-09-27 | MIT OR Apache-2.0 | ✅ SSE | ✅ | ❌ | ❌ | ❌ | **可选 provider 层**（无编排） |
| **async-openai** | [async-openai](https://crates.io/crates/async-openai) · [64bit/async-openai](https://github.com/64bit/async-openai) | 0.42.0（2026-09-09），MSRV 1.75 | 2019 | 2026-09-09 | MIT | ✅ | ✅ | ❌ | ❌ | ❌ | **可选 provider 层**（只要 OpenAI 兼容时最省） |
| **rmcp（官方 MCP SDK）** | [rmcp](https://crates.io/crates/rmcp) · [modelcontextprotocol/rust-sdk](https://github.com/modelcontextprotocol/rust-sdk) | 3.5.0（2026-09-28），MSRV 1.88 | 3959 | 2026-09-28 | Apache-2.0 | ✅ | ✅ `#[tool]` 宏 | ❌（协议层） | ❌ | ✅ client/server、stdio/SSE/Streamable HTTP、`TokioChildProcess` | **直接依赖（工具通道）** |
| **agent-client-protocol（ACP Rust SDK）** | [agent-client-protocol](https://crates.io/crates/agent-client-protocol) · [agentclientprotocol/rust-sdk](https://github.com/agentclientprotocol/rust-sdk) | 2.2.0（2026-09-18） | 209（规范仓库 [agent-client-protocol](https://github.com/agentclientprotocol/agent-client-protocol) 4347） | 2026-09-28 | Apache-2.0 | ✅ | —（协议层） | ✅ Proxy/Conductor 链 | ✅ 会话 resume/fork、持久会话 | ✅ `agent-client-protocol-rmcp` | **直接依赖/强参照（宿主↔agent IPC 契约）** |
| goose（参考实现） | [aaif-goose/goose](https://github.com/aaif-goose/goose)（原 block/goose） | workspace 1.52.0（`rust-version` 1.94.1） | 54737 | 2026-09-28 | 未逐一核验 | ✅ | ✅ | ✅ | ✅ | ✅ MCP 原生 | **仅借鉴**（Rust 二进制，未作为库发布） |
| codex（参考实现） | [openai/codex](https://github.com/openai/codex)（`codex-rs/`） | 未见 crates.io 发布 | 126787 | 2026-09-28 | 未逐一核验 | ✅ | ✅ | ✅（`core`/`agent-*`/`exec` 多 crate） | ✅ | ✅ `ext/mcp`、`codex-mcp` | **仅借鉴**（crates.io 上的 `codex-protocol` 0.63.0 属第三方 fork [namastexlabs/codex](https://crates.io/crates/codex-protocol)，非官方） |
| 次要 | [swarms-rs](https://crates.io/crates/swarms-rs) 0.2.1（2025-09-08，179★，2025-12-15 停更）· [agentai](https://crates.io/crates/agentai) 0.1.5（2025-07-20，171★）· [llm](https://crates.io/crates/llm) 1.3.8（2026-04-19）· [rig-compose](https://crates.io/crates/rig-compose) 0.5.0（第三方，0★） | — | — | — | — | — | — | — | — | — | **不适用/可忽略** |

## 2. 关键取舍依据

**依赖体积**：`rig-core` 0.42 的 `default` feature 已含 `derive`，另加 `native-tls`/`rayon`/`pdf`/`epub` 等可选 feature（crates.io feature 列表），实际引入 `reqwest`+`tokio`+`serde`+`schemars` 量级依赖；`rmcp` 3.5.0 同量级。两者都远小于"自写 20+ provider + SSE 解析 + tool schema"的成本。必须用 `default-features = false` + 精确 feature 白名单，禁用 `pdf/epub/audio/image` 等无关集成。

**锁定风险**：rig/swiftide/autoagents/adk-rust/ai-agents 全部 pre-1.0（rig 0.42.0、swiftide 0.32.1），且发版节奏快（rig 三个月内 0.36→0.42；adk-rust 一个月内 v2.0→v2.2；swiftide 0.32.0 明确标 BREAKING）。上游 API 变动不应穿透到 `harness-api`。

**与 Python 契约对接**：`docs/agent-harness-architecture.md` 已固定 `HarnessRuntime` 语义（`start/overview/list_runs/snapshot/detail/messages(run_id, after_version)/inbox/send/cancel/respond_interaction/delete/subscribe/evaluation`，含子会话、消息版本号、指令箱、验收记录、人工批准）。没有任何现成 Rust 框架提供这套语义——框架的 `Agent`/`Environment`/`Session` 抽象与之不重合，套用会形成双层抽象，且必须在框架之上再写一遍同样的语义层。**契约层与会话/审批/编排层必须自写**；成熟库只应出现在其下方的"模型调用 + 流式 + tool calling + MCP 客户端"管道层。

**IPC 通道**：`rmcp` 的 stdio transport 与 ACP 的 JSON-RPC stdio 都证明"子进程 + JSON-RPC"是 Rust agent 生态的主流边界；harness 侧已预留版本协商位（2026-09-28 时为 `harness-api::PROTOCOL_VERSION`，现为 `harness-api::ABI_VERSION`——但该版本号目前只约束宿主⇄插件，与主模块的 IPC 版本无关），与 ACP 的版本化连接设计一致。原生扩展（pyo3 0.29.2 + maturin 1.15.0）与 `docs/harness.md` 的"各自构建、各自发布产物"约定冲突，优先级最低。

## 3. 结论

**从零实现编排层，复用管道层**——不是"二选一"。

1. **harness-api 自写，零外部框架依赖**：只放 serde 类型 + 协议版本 + JSON-RPC/stdio 帧格式，把 `HarnessRuntime` 的语义（run/session/子会话/消息版本/inbox/审批/验收）定义为 Rust 侧契约。这是唯一能对齐 Python 侧的部分，不可外包。
2. **harness-core 的模型与工具管道外购**：
   - 首选 `rig-core` 0.42.0（MIT，8.7k★，生产用户名单含 Neon/St Jude/ilert）+ 可选 `rig-agent`，用一层薄 adapter 隔离，禁用多余 feature。
   - MCP 直接接官方 `rmcp` 3.5.0（Apache-2.0，15.7M 近 90 天下载），不要经框架转手——rig 0.42.0 的 MCP 还是 `rig-agent` 的 optional feature（rmcp v2），独立 `rig-rmcp` 尚未发布。
   - 若嫌 rig 依赖重，退路是 `async-openai`（0.42.0，MSRV 1.75）或 `genai` + 自写 ReAct 循环（P-Agents 用 3 个 provider 走到可用，说明这条路的代码量可控）。
3. **仅借鉴设计，不引依赖**：`swiftide`（agent harness + typed task graph + MCP toolbox + pause/resume/审批）、`Srimi1/P-Agents`（模块切分 `agent_core`/`harness_core`/`subagents`/`runtime`/`cli`、JSONL 事件流、审批 fail-closed、子 agent 上下文隔离、上下文压缩）、`ai-agents`（YAML 声明式 agent + 工具策略/审批 + 多 agent 路由）、`adk-rust`（session/artifact/memory 的 crate 划分与 ACP/A2A 接入方式）、`goose`/`codex`（真实 harness 的 crate 边界与 execpolicy 设计）。
4. **明确不要动的**：`llm-chain`（停更）、`langchain-rust`（发版停滞）、`kalosm`（定位不同）、`tpt-ai-agents`（未发布）、`swarms-rs`/`agentai`（停更）。

## 4. 未验证与取证限制

- GitHub 匿名 API 限流（60/h）用尽后，star/pushed_at 用 `ungh.cc` 交叉校验；两处数据一致。
- 沙箱内 `docs.rs`、`raw.githubusercontent.com`（经 web_fetch）不可达，故 **kalosm 的 tool calling / agent 能力未验证**（第三方报告称"无 tool calling 与 agent 委派"，[来源](https://github.com/bobmatnyc/trusty-tools/blob/main/docs/trusty-agents/research/rust-ai-frameworks.md)，该报告日期 2026-04-22，其中 rmcp 记为 v1.5.0，已明显过时）。
- `adk-*` 系列下载量（`adk-core` 近 90 天 32k）与 star（687）严重不匹配，**存疑**，可能含 CI/镜像下载，不可当作采用度证据。
- goose / codex 的许可证未逐一核验（未读其 LICENSE 文件）。
- 所有版本号、star、日期均为 2026-09-28 快照，会随上游变化。

## 5. 主要来源

- crates.io：[/crates/rig-core](https://crates.io/crates/rig-core)、[/crates/swiftide-agents](https://crates.io/crates/swiftide-agents)、[/crates/llm-chain](https://crates.io/crates/llm-chain)、[/crates/langchain-rust](https://crates.io/crates/langchain-rust)、[/crates/kalosm-language](https://crates.io/crates/kalosm-language)、[/crates/autoagents](https://crates.io/crates/autoagents)、[/crates/adk-rust](https://crates.io/crates/adk-rust)、[/crates/ai-agents](https://crates.io/crates/ai-agents)、[/crates/aisdk](https://crates.io/crates/aisdk)、[/crates/genai](https://crates.io/crates/genai)、[/crates/async-openai](https://crates.io/crates/async-openai)、[/crates/rmcp](https://crates.io/crates/rmcp)、[/crates/agent-client-protocol](https://crates.io/crates/agent-client-protocol)、[/crates/pyo3](https://crates.io/crates/pyo3)、[/crates/maturin](https://crates.io/crates/maturin)
- 仓库：rig [README](https://github.com/0xPlaygrounds/rig)（`rig-rmcp` [crate README](https://github.com/0xPlaygrounds/rig/blob/main/crates/rig-rmcp/README.md)、[`rig-agent` README](https://github.com/0xPlaygrounds/rig/blob/main/crates/rig-agent/README.md)）、swiftide [README](https://github.com/bosun-ai/swiftide)、AutoAgents [README](https://github.com/liquidos-ai/AutoAgents)、adk-rust [README](https://github.com/zavora-ai/adk-rust)、ai-agents [README](https://github.com/geminik23/ai-agents)、aisdk [README](https://github.com/lazy-hq/aisdk)、P-Agents [README](https://github.com/Srimi1/P-Agents)、tpt-ai-agents [README](https://github.com/tpt-solutions/tpt-ai-agents)、rmcp [README](https://github.com/modelcontextprotocol/rust-sdk)、ACP [Rust SDK](https://github.com/agentclientprotocol/rust-sdk) 与 [规范](https://agentclientprotocol.com/)、[goose](https://github.com/aaif-goose/goose)、[openai/codex](https://github.com/openai/codex)
- 内部依据：[docs/harness.md](harness.md)、[docs/agent-harness-architecture.md](agent-harness-architecture.md)

## 6. 工程决策记录参考（2026-11-08 补充）

[DSH 工程决策看板](https://czm15053.github.io/write-notes-like-deepseek-demo/)是工程取舍记录的参考，
不属于上表的 Rust 可依赖库，不改变 2026-09-28 的版本调查快照。
可借鉴其可判定不变量门禁、能力角色与明确取代关系；使用案例时核对记录状态和正文修订，
不把历史提案当作当前运行能力，也不复制多包或全插件结构。本项目的采纳范围见 [架构决策记录](decisions/index.md)。
