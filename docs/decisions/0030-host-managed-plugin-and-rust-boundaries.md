# 0030 Python 宿主的依赖、受管插件准入与 Rust 进程边界

状态为提议，日期为 2026-11-22。依赖规模已在源码副本复算，受管插件开放与跨语言协议均待实施和验收。

Python Host 负责会话、授权与执行证据，插件管理器负责包和工具版本，操作系统后端负责实际隔离。建议先合入两次小的依赖调整。受管插件按隔离能力单独发布。Rust 有具体调用方时再引入，不作为前两项的前置条件。

## 1. 用两处职责调整缩小导入循环

`tools/check.py` 用 Grimp 建立 `personai` 的静态导入图，再用 Tarjan 找出能互相到达的最大模块集合。函数内部的导入也计入。基线为 `7facbc4` 加当日工作区改动，共 257 个模块、971 条边，非平凡的强连通分量大小依次为 15、10、9、8、5、2、2。新增单向依赖本身不会扩大循环，形成返回路径才会。

15 个模块分布在 `agent.{artifacts,file_permissions,sessions,tool_context,tool_evidence}`、`attachments.store`、`memory.{embeddings,store}`、`security.execution` 和 `tools.{approval,capabilities,file_sandbox,policy,policy_engine,types}`。Astra 对组内 42 条边逐条试删，单边改动的最好结果为 13。下表的数值是在独立源码副本上逐步移动真实代码、每步重新运行仓库的 `largest_cycle()` 得到的。

| 合入批次 | 改动与依赖方向 | 测得的全库最大组 |
| --- | --- | --- |
| 一 | 将四行 `study_import` 路径回调从 `tools/capabilities.py` 移到唯一注册它的 `tools/builtin.py`。执行和权限预检继续调用同一个 `file_sandbox.import_paths`。这样移除了 `capabilities → file_sandbox`。 | 15 → 13 |
| 二，第一步 | 将 `agent/tool_evidence.py` 的 `redact_text`、两个相关正则定义与 `_clip` 移到只依赖标准库的 `common/redaction.py`。`tool_evidence` 本身继续导入并使用该函数。让 `memory.store.correct` 直接依赖公共函数。 | 13 → 11 |
| 二，第二步 | 将 `agent.artifacts.normalize_outputs` 的脱敏依赖也指向 `common.redaction`。结构化证据、事件入库与产物校验各归原模块。 | 11 → 10 |

此时存在两个各含 10 个模块的组。继续缩小全库最大值需要分别处理，当前无需为这个数字改写会话或权限模型。把导入藏进动态加载会削弱静态检查。`tool_context.current()` 在使用点验证 Host 所有的会话与轮次，拆除此依赖会改变撤销语义。[0004 工具上下文校验](0004-tool-context-validation.md)

实施时，第一批核对导入目标、每个输入文件和输出目录的读写权限及顺序，并检查仓外扩展是否使用过 `capabilities.study_import`。第二批覆盖显式密钥、多行文本、截断与 `limit=None`，保留原有 `tool_evidence.redact_text` 导入者的行为。用本地 `tests.test_study_ingest`、`tests.test_tool_evidence`、`tests.test_artifacts` 和权限回归验证，再跑 `tools/check.py`。两批分别通过后，同批将 `MAX_CYCLE_MODULES` 从 15 降到 13、再降到 10。

## 2. 受管会话怎样获得一次沙箱插件调用

今天的本地 MCP 工具注册为 `ToolCapabilities(process=True, network=True)`。`ToolCapabilities.validate()` 限制普通进程的能力组合，`PolicyEngine._resources()` 检查进程和网络，`check_process()` 会拒绝受管会话。0008 已能通过 `MCPProcess.run_sandboxed()` 启动受限 Python，后台启用插件和会话获准调用分别有自己的入口。[0002 审批与隔离](0002-approval-and-isolation.md) · [0008 Windows 后端](0008-windows-sandboxed-plugin-execution.md)

**首批建议只承诺一个场景**。用户从本机桌宠的受管会话，把显式输入的一段文本交给指定版本的已启用 `python-stdio` 插件，收到有长度上限的文本，例如字数统计。Host 选用便携包内经发布清单校验的 Python，只为本次 AppContainer 授权读取插件入口目录，共享能力 SID 只读运行时。使用容器自己的临时目录，每次调用创建并清理独立 profile。首批准入清单按包摘要与具体工具管理，排除开发链接、`keepAlive`、宿主凭据或配置注入、工作区文件、持久数据、联网与文件导出。QQ、转发、后台及来源不明的会话不进入这条路径。HTTP MCP 继续使用自己的网络策略。[0029 插件信任、配置与更新](0029-plugin-automation-and-ecosystem.md)

| 检查点 | 权威所有者与动作 | 失败处理 |
| --- | --- | --- |
| 注册与工具可见性 | 由 Host 把受限执行契约绑定到注册表里的真实 `ToolSpec`，记下包摘要、`generation`、工具名、输入 Schema 和运行时身份。注册表包装或重建工具时，由 Host 显式重绑或撤销。只向符合来源和策略的会话展示。 | 未绑定、旧绑定及同名工具均无法使用此能力。 |
| 审批完成、启动之前 | Host 用 0004 复核有效会话、轮次、取消及最新权限。策略层单独表示“需要后端启动受限进程”和“需要会话授予联网”。插件声明、`trustPolicy`、工作区自动信任均不能签发执行契约。后端须在运行任何插件代码前确认能兑现所需隔离。 | 缺失保证、封网策略与实际能力冲突或上下文过期时，记录拒绝，启动次数为零。 |
| 发现与发送 | `PluginManager.call()` 在当前代次取得调用资格，使用同一受限进程执行 `initialize`、`tools/list` 与 `tools/call`。发送前再核对工具清单、Schema、最终参数、活动轮次及包代次。工作线程通过 Host 绑定的本次调用上下文复核，缺少上下文时拒绝。 | 停用、升级、取消或发现差异时终止该次调用并回收。以请求发送为界，已发送后结果不明就记录中断，禁止自动重放。 |
| 返回与回收 | 仅接收有大小上限的文本，以 `untrusted_output` 交回现有工具结果路径。界面说明结果可能随会话发给模型服务。记录执行 ID、代次、隔离档及结局，按现有证据规则脱敏。用超时约束进程树清理和权限回收。 | 协议异常或清理失败须进入证据。清理失败的隔离环境退出可用集合。 |

这里需要一种仅由 Host 构造的受限进程契约。普通进程继续走 `check_process()`，需要网络的工具继续走 `require_network()`。仅当后端能完整兑现离线契约，策略层才可在封网会话中接受该契约。复用工作区 shell 的身份会引入项目写入与联网权限。插件名、清单自述、`readOnlyHint` 或可复制的能力字段均不能证明执行路径。[0021 工作区命令](0021-sandboxed-workspace-shell.md)

### 发布判据

`sandbox_windows` 当前报告文件写和进程树清理为 `full`，文件读、网络与资源限制为 `partial`。0008 的 4 轮各 34 项探针来自同一台 Windows 11 家庭版。系统目录仍可读，只有限单进程内存和进程数，企业策略、回环豁免及部分本地 IPC 缺少证据。现有 `SandboxGuarantee` 契约要求必需项达到 `full`，凭当前报告，受管调用应继续拒绝。[0008 探针与证据边界](0008-windows-sandboxed-plugin-execution.md)

开放前由后端给出可判定的具体保证，包括保护宿主私有目录、阻断网络及能代理宿主操作的 IPC、限制总资源和清理子进程。若细分保证，只能在其定义范围内判定 `full`，同时记录允许读取的系统资源、限额与支持的系统配置。发布方提供跨配置验证，运行时识别当前配置，无法识别即拒绝。首批只用标准库，插件依赖或其他运行时另行验收。

| 验收场景 | 必须观察到的结果 |
| --- | --- |
| 支持环境上的文本统计 | 从真实受管会话经策略、管理器和 stdio 得到正确结果。插件只收到指定文本，进程结束后无残留。 |
| 隔离项缺失、伪造同名工具、来源不符、审批等待中撤销 | 在插件代码启动前拒绝。即使有历史允许规则，也能看到同一拒绝原因。 |
| 启动后取消、发现时升级、Schema 漂移、发送后断管 | 发送前失效时调用次数为零。发送后不重放，终态、清理和证据可核对。 |
| 支持与不支持的 Windows 配置 | 用合成数据和宿主正对照验证宿主私有文件、网络、IPC、总资源与进程树。宿主自身无法访问的对照标为未定论。隔离资格失效时撤回准入，禁止回退到普通进程。 |

## 3. Rust 作为可选子进程

`anon_harness` 当前是独立 workspace。`harness-core` 启动会准备 `~/.harness`、加载 `target/debug` 下的示例动态库、向 stdout 写日志，然后才选择默认的 TUI。`harness-api` 的 `ABI_VERSION = 2`、`HostApi` 和 `RawService` 服务于 Rust 进程内的动态插件。Python 若直接加载该库，就要共同承担指针布局、生命周期与崩溃风险。[Rust Harness 现状](../harness.md)

建议的第一个调用是离线读取随包 Rust 组件的协议版本和内建能力。只有出现需要消费该信息的调用方，或某项具体工作有可测收益时才启动原型。Python 按需启动固定版本、可核验的二进制，使用继承的私有 stdin/stdout。Rust 在处理 `prepare_home`、示例库或 TUI 之前选择机器入口。这个入口无需读用户目录。子进程身份只用于隔离故障，加载不可信原生代码仍需专门的操作系统隔离。

| 契约 | 首个版本的约定 |
| --- | --- |
| 线协议 | UTF-8 逐行 JSON-RPC 2.0，以 `initialize` 协商独立于 Rust ABI 的协议版本，再调用 `capabilities.describe`。方法和结果有固定 Schema，一次只允许一个在途请求，响应必须匹配 ID。双端限制帧长与超时。stdout 专用于协议，Host 并行读取并限量脱敏 stderr。 |
| 权限 | Python 拥有会话状态、审批、模型凭据和执行证据。输入只含本次方法所需字段，子进程只返回结构化结果。Host 用本地记录关联请求 ID，拒绝未知方法、子进程主动请求和伪造事件。启动时使用最小环境与受控工作目录。 |
| 故障与撤回 | 版本不兼容、畸形响应、超限、超时或取消时关闭管道，限时终止进程树并结算请求。按需调用报告组件不可用，桌宠普通启动与会话继续运行。后续若引入有副作用的方法，断管后按结果未知结算，禁止自动重放。 |

原型验收应覆盖独立启动、握手、版本不匹配、错误 ID、超长输出、取消和子进程崩溃，同时确认用户目录未写入、无示例动态库加载、无残留进程。撤回时移除 Python 调用方即可。沙箱准入与 Rust 原型各自有独立发布决定，首个可单独交付的改动是第一节的四行路径回调。
