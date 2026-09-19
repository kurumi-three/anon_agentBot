# PersonAI Agent Harness 架构

桌宠空间是 Harness 的可视化控制面。模型执行、会话记录和桌宠表现分别由不同层负责，共用已有的会话身份和运行状态：

```text
桌宠空间 / QWebChannel
        │ 创建任务、实时活动、追加要求、控制、档案
        ▼
HarnessRuntime
        ├── HarnessController → 按 HarnessSpec 选择执行策略
        │       ├── AgentHost → 单 Agent / provider runtime
        │       ├── task_execution → 顺序多 Agent
        │       └── delegation → 拆解式多 Agent
        └── agent_session_service → 查询、指令分发、空间投影
                ├── AgentHost → 实际运行、取消、交互与控制
                └── SQLite + EventBus → 持久记录与实时事件
```

## 当前已经落地的契约

### 唯一桌宠助手（2026-09-18）

桌宠空间的新委托统一由当前桌宠处理。用户不再配置或选择长期帮手角色；能力来自已有工具注册表、权限策略以及按需加载的 pack/knowledge，而不是另一套人设。创建委托、便签、定时任务、重新委托和验收返工均走同一执行入口。

- `assistant_identity.py` 提供稳定身份 `pet` 和目标 `agent-target-personai-pet`。名称来自与聊天相同的 `load_default_role()`；改名或切换模型不改变会话引用的目标 ID。
- `HarnessSpec(objective=...)` 的 `single` 策略默认使用桌宠目标，不要求 member 文件存在。目标使用当前默认模型，没有单独的帮手 provider 配置。
- `ChatApiRuntimeHandle` 在后台执行线程中为每轮请求重建 `build_system_prompt(user_message=...)`，复用角色、相关记忆、习惯、上下文、knowledge 和 pack，再附加任务执行约定。追问与恢复同样刷新。工具调用、确认、取消和轮数上限仍由现有 runtime/tool policy 执行，没有放宽权限。
- 新委托不再使用原帮手路径的 600 字提示约束或固定 800 token 上限；输出限制交由已有模型配置处理。
- UI 的快照新增 `assistant`；新建委托去掉成员多选和“新增帮手”，右栏展示“我的桌宠”、执行状态、资源及已有验收区。进度来自已有运行事件，不伪造规划或验证阶段。
- 停止在应用启动时注册旧帮手互聊服务，同时移除相应开关。没有新增后台轮询。

兼容边界：旧成员配置、历史消息、参与者和多 Agent 引擎保留。历史发言保持原作者，不改写成桌宠发言；打开档案不会自动播种默认帮手。旧会话续问仍按原执行目标处理；重新放回委托箱则创建桌宠的新运行。`list_targets()` 只列出桌宠，旧 target 仍可按 ID 解析，以支持历史会话。桌宠全局身份、每次运行的 session ID 和内部验收器身份相互独立。

本次没有新增任意能力名称到工具权限的映射，也没有自动路由多个模型或动态子任务池；这些仍应在确有需要时基于现有工具策略实现。一个桌宠角色可以使用多个独立执行步骤，但不需要为每个步骤创建人格。独立验收仍保留中性检查指令和版本约束，不因唯一桌宠身份而取消。

- `HarnessSpec`：一次运行的目标、策略、目标 Agent 或参与者、工作区和系统指令。
- `HarnessController`：统一启动、查询和取消入口，复用现有 `AgentHost`，不创建第二个 runtime registry。
- `HarnessRuntime`：桌宠空间使用的无界面业务入口。`runId` 就是已有的 `sessionId`；不新增状态机、定时器、后台线程或消息缓存。
- 桌宠接线：`WorkspaceManager` 的桌宠委托启动/停止，以及 `_TaskCanvasBridge` 的列表、详情、增量消息、追加要求、控制、交互回复、删除和会话事件均经由 `HarnessRuntime`；旧多 Agent 会话保留兼容控制入口。
- `agent_harness_specs`：与会话同事务保存启动规格；重新打开桌宠空间仍可通过会话详情读取。
- 父子关系：顺序协作中的每个子 Agent 使用父会话和当前参与者轮次，档案柜可以展示完整执行链。
- 取消传播：桌宠空间停止 Harness Run 时，同时取消协调器和已登记的子 Agent。

## HarnessRuntime 接口

| 接口 | 行为 |
| --- | --- |
| `start(spec, ...)` | 经 HarnessController 启动既有执行策略，返回会话身份 |
| `overview(recent_limit=60)` | 同一批会话卡片生成统计和空间投影，供工作桌与档案柜使用 |
| `list_runs(...)` | 按状态、类型及是否包含子会话筛选 |
| `snapshot(run_id)` | 返回 `runId/sessionId`、`phase/status`、工作区、参与者、启动规格、消息数、最新版本及控制能力 |
| `detail(run_id, ...)` | 保留现有分页详情结构，包括消息、轮次、子会话、指令、资源和待交互事项 |
| `messages(run_id, after_version=0, limit=100)` | 按消息版本增量读取，返回 `nextVersion/latestVersion/hasMore` |
| `inbox(run_id, limit=100)` | 只读取 `pending/processing` 指令；在数据库中先过滤再限量，保持插入顺序，不领取或确认指令 |
| `send(run_id, content="", ...)` | 根据会话类型选择输入方式，也支持显式指定控制命令 |
| `cancel(run_id)` | 经 HarnessController 调用 AgentHost 的真实取消入口 |
| `respond_interaction(...)` | 复用现有人工批准、拒绝、修订逻辑 |
| `delete(run_id)` | 复用会话删除的运行中保护及父子记录处理 |
| `subscribe(run_id, callback, ...)` | 返回退订函数；默认含子会话，`None` 订阅所有会话 |
| `evaluation(run_id)` | 最新验收记录，带 `stale/currentVersion`；没有记录返回 `None` |
| `evaluation_history(run_id)` | 该会话全部验收记录，新的在前 |
| `begin_evaluation(run_id, criteria=...)` | 对当前已完成产出开始验收；同一产出重复调用返回 `already_started`，旧结论过期则新建记录 |
| `submit_evaluation(run_id, status=..., results=..., summary=...)` | 记录 `evaluating/accepted/rejected/blocked`；产出已更新时返回 `evaluation_stale` |
| `rework_request(run_id, note=...)` | 组装返工委托（标题、正文、参与帮手），不创建任何东西 |

未找到会话时，`snapshot/detail/messages` 返回 `None`，Inbox 返回空列表；发送指令返回结构化失败结果。

### 指令与事件约定

`send` 未指定 `command_type` 时，运行中的单助手 `chat_api` 会话使用 `append_instruction`；已结束的单助手会话使用 `input` 开始续问；`discussion/delegation` 使用 `append_instruction`。`pause/resume/retry_agent/reconverge/cancel` 等显式控制命令允许没有正文，业务有效性由控制服务判断，单助手只接受追加、暂停、继续和取消。

调用方可以传入 `client_submit_id`；省略时自动生成，并通过 `clientSubmitId` 返回。重试同一请求必须复用该编号，才能避免重复创建轮次或指令。相同正文配不同编号仍是两次提交。取消保留 AgentHost 的语义：请求取消不等于所有后台收尾已完成，以后续状态事件为准。

`subscribe` 默认输出 `workspace.*` 事件；桌宠桥接使用 `raw=True`，保持已有 `agent.runtime.delta` 等流式事件的名称和内容。回调在事件发布线程执行，Qt 桥接继续通过 Signal 切回 GUI 线程；销毁窗口资源时退订。没有新增轮询。

### 当前能力限制

- 单助手 `chat_api` 支持执行中追加要求、暂停和继续，通过 `HarnessRuntime.send` 或显式控制命令进入 SQLite Inbox。直接调用底层 `AgentHost.send_input` 仍保留 `session_busy` 保护，防止同一会话同时启动两个 runtime。已结束后可继续下一轮。
- 顺序多 Agent 引擎在每个帮手边界设置安全检查点，支持追加要求、暂停、恢复、指定帮手重试和重新汇总；正在执行的单个 Agent 仍会运行到它自己的取消检查点。控制命令通过 SQLite Inbox 排队，`controllable` 表示当前协调器仍有控制绑定。
- 委托式引擎使用已有的控制器能力，能否操作以当前会话的 `controllable/cancellable` 和服务返回值为准。
- `phase` 是显示投影：通常等于 `status`；运行中有待交互事项时显示 `waiting_for_input`。它不写入第二套持久状态。

### 单助手执行中控制（2026-09-18）

- `runtime_controls.py` 在后台工作线程读取原有 `agent_session_commands`，不增加第二套队列或人设。重复 `client_submit_id` 复用同一指令；界面显示“已收到，等待处理”“已应用”“失败/已取消”。“已应用”表示加入后续模型上下文，不代表任务已经完成或通过验收。
- 暂停请求先投影为 `pausing`；模型请求或正在执行的工具结束后，到达检查点才变为 `paused`。暂停时通过条件变量等待，不做循环查询；追加要求保持 pending，继续后按顺序注入。等待工具授权时也可暂停，继续仍保留原权限检查。
- 新要求在模型计算工具计划期间到达，会丢弃未执行的旧计划。在一批工具之间到达，会保留已完成工具的结果，为其余调用补上明确的未执行结果，再交给模型重新判断，保持工具协议完整。
- 最终回复期间收到补充要求，会清理界面上过时的流式片段，再调用模型处理补充内容；只有最终交付写为本轮 response。任务关闭与控制分发通过同一锁仲裁，结束瞬间的迟到要求明确返回失败，不能重新把终态会话改成运行中。
- 取消会唤醒暂停或等待确认的线程，未应用的指令标为 cancelled；请求失败时未消费指令标为 failed。重启沿用原有中断恢复机制，不自动重放可能产生副作用的工具步骤。
- 桌宠空间在运行中和暂停时保留输入框；单桌宠不显示选择帮手、指定重试或重新汇总。浏览器模拟界面同步支持这些交互。

边界：暂停不能强行中断已发出的模型请求或正在执行的工具，也不会撤销已发生的文件修改；实际等待时间受请求超时和工具执行时长影响。本轮没有增加跨进程断点续跑。

验证：`personai.test_runtime_controls` 使用临时 SQLite 与模拟模型覆盖追加幂等、暂停/继续、取消、失败、完成竞争、工具计划失效、权限等待和退回纯聊天等场景；前端覆盖运行/准备暂停/已暂停的输入区、控制不可用和流式替换。

真实 QWebEngine 冒烟（`tools/smoke_task_canvas.py --live-controls`）通过实际按钮和 QWebChannel 完成“追加 → 暂停 → 继续 → 新回复”，断言暂停期间追加指令仍 pending、恢复后的请求包含补充要求、三条指令最后均 completed。模型调用使用模拟器，数据库为临时目录，不访问用户 API。

该验证同时复现并修复了验收读取的 SQLite 锁竞争：会话快照已经持有读事务时，验收查询另开连接可能被等待提交的写线程挡住，形成互相等待。验收读取现在复用同一快照连接，写入仍使用独立连接；并发测试会先确认其他读连接确实被写线程阻挡，再验证快照内的验收读取可以完成。

### 工具执行证据与空间展开（2026-09-19）

桌宠空间聊天区标题下新增可折叠的「工具执行记录」。用户仍然只面对当前桌宠，不需要新增帮手角色，也不需要打开另一套管理页面。每一步可以展开查看工具名、执行状态、参数摘要、结果摘要、错误、处理器耗时，以及对应的 turn/call/执行记录编号。

实现路径：`tools.loop → ChatApiRuntimeHandle → RuntimeEvents.on_tool_evidence → AgentHost → tool_evidence → SQLite / EventBus → HarnessRuntime → QWebChannel → ToolExecutionPanel`。

- `agent_tool_executions` 保存真实工具尝试；同一次尝试的准备、等待授权、执行、结束更新同一行。每次尝试单独生成 ID，不能用可能被供应商复用的 call ID 去重。终态不可被迟到事件改写，活动状态也不会倒退。
- 状态包括 `pending/waiting/running/completed/failed/rejected/skipped/cancelled/interrupted`。拒绝、修改方案或新要求导致未执行的步骤有明确原因。工具已经开始但运行被取消/中断且没有结果时，显示「结果未确认」并保留可能已产生副作用的警告，不宣称回滚、不自动重试。
- 工具开始前必须成功写入证据；记录失败则不执行该工具。工具完成后记录失败也不会退回普通聊天或重放操作。证据收尾失败不会阻止会话自身结束；磁盘不可用时不能保证最后一条结果成功保存。
- 当前覆盖经过 `AgentHost` 的 `chat_api` 工具循环；旧历史不回填，普通纯文本回答不伪造步骤。每个页面查询当前会话自身的工具；历史多 Agent 的子会话记录按各自 session 查询，不隐式聚合为父会话操作。
- 详情响应附带 `toolExecutions` 首批记录；`HarnessRuntime.tool_executions(run_id, before=0, limit=100)` 和桥接 `toolExecutions` 可读取较早页，单页上限 200。最新页与早期页内均按执行序号升序展示；分页游标 `before` 指向当前最早序号，独立于聊天消息的 version。
- 窗口打开时读取最近 100 条，更多记录点击加载；每一步默认收起，整个面板也可收起。只有当前选中会话的工具事件更新面板；切换任务后丢弃旧请求。实时事件不触发全工作区或全会话详情重读，没有新增轮询或模型请求。
- `agent.tool.updated` 发布落库后的脱敏记录；空间投影事件为 `workspace.tool.updated`。SQLite 读取沿用当前会话快照连接，避免嵌套查询造成读写锁竞争。删除会话时证据随外键级联删除，不删除工具实际生成的外部文件。

安全边界：记录是**限长摘要**，不是完整文件、请求或模型内部推理。参数中的口令/密钥字段做替换，正文、图片与二进制等载荷省略；结果/错误处理当前供应商密钥、已识别参数凭据、常见鉴权文本和 URL 凭据，并限长。摘要按纯文本展示，不执行返回内容、不自动打开路径或链接。规则脱敏不是通用隐私识别器，任意自然语言里的个人信息仍可能进入摘要；这也不是新增加密存储机制。

`executed=true` 表示调用过工具处理器，不保证操作已成功，也不等于整个任务通过验收；`duration_ms` 仅统计处理器耗时，不包含模型请求或人工等待。产物关联、跨进程断点续跑、自动规划与沙箱并未在此步骤新增。

验证：`personai.test_tool_evidence` 覆盖真实 Host/运行时链路、权限拒绝、工具失败、输入使旧计划失效、记录失败阻止操作与重试、脱敏、分页、取消的未知结果、重启恢复及级联删除；桥接测试确认执行事件不触发全量快照，授权确认仍刷新。前端测试覆盖终态防回退、分页与事件合并、会话隔离及工具返回内容的安全显示。

`tools/smoke_task_canvas.py --tool-evidence` 在临时数据目录通过模拟模型执行 105 次无副作用工具调用，清空事件历史、更换 Host 后打开真实 QWebEngine 窗口，再通过真实按钮展开记录并从 100 条加载到 105 条。该验证不访问用户模型接口，不写用户任务，也不把模拟调用当成生产能力验收。

### OCR 引擎迁移（2026-09-19）

从 PaddleOCR 迁移到 RapidOCR（onnxruntime 后端，PP-OCRv6 小模型 ONNX 导出）：

- **依赖体积**：从约 690 MB（Paddle 框架 + pandas + paddlex）降至约 130 MB
  （onnxruntime + rapidocr），venv 从 1.66 GB 降至 1.29 GB，节省约 366 MB。
- **兼容性**：不再依赖 Paddle 框架，消除 oneDNN 在部分 CPU 上的崩溃风险；
  模型随包自带，首次调用无需联网下载。
- **识别效果**：使用同一套 PP-OCR 权重的 ONNX 导出，中英混合识别能力不变。
- **性能配置**：构造时传入 `EngineConfig.onnxruntime.intra_op_num_threads=2`，
  限制单次推理的 CPU 并行度，保持现有线程控制策略。
- **API 兼容**：`automation/ocr_service.py` 同时支持 rapidocr 3.x（返回
  RapidOCROutput 对象）和旧的 rapidocr_onnxruntime 1.x（返回列表），
  parse_ocr_output 统一为 OCRResult 结构。
- **测试覆盖**：单元测试覆盖两代返回结构解析、模型加载、缓存、置信度过滤、
  线程参数及加载失败降级；性能守卫测试确认不在构造时联网或加载重量模型。

迁移路径：`requirements.txt` 和 `requirements-automation.txt` 移除 paddleocr /
paddlepaddle / paddlex，改为 rapidocr>=3.9 + onnxruntime>=1.17；
`personai.spec` 更新隐式导入列表；文档和设置界面文案同步更新。

### 执行前任务确认（2026-09-19）

「发起委托」保留标题与任务说明，并新增默认收起的「执行前任务确认（可选）」：操作范围、限制要求、验收条件（一行一条）。简单委托可以留空；填写后与任务一并保存，执行记录上方可展开查看原约定，不增加独立页面或助手角色。

- `task_contract.py` 统一校验和规范化 `scope / constraints / acceptanceCriteria`。范围和限制各最多 2000 字，验收条件最多 20 条、每条最多 500 字；去空白、去重复，拒绝未知字段或错误类型。桥接 `createConfirmedTask` 先校验再创建，只返回明确的任务 ID 和快照，不执行任务、不授予工具权限。界面收到创建成功后才调用已有的开始入口。
- 可选 `taskContract` 同时保存在委托记录和该次运行的 `HarnessSpec` 中。普通任务状态更新不能改写确认字段；会话启动规格作为本次运行的原始约定保留。旧任务、旧会话没有此字段时沿用原行为，不回填或猜测条件。
- `AgentHost` 从持久启动规格读取约定，经 `RuntimeRequest` 传给 `ChatApiRuntimeHandle`。每轮刷新桌宠人设与记忆后，再附加任务约定，因此执行、追问和恢复不会因重建 system prompt 丢失要求。开始任务不新增模型规划请求，不增加后台轮询。
- 人工与自动验收都经 `agent_evaluation.begin` 合并原始验收条件。原条件保留为必要条件，补充条件追加、按文本去重，调用方传空列表或同名非必要条件不能删除或降级原条件。自动评审同时收到原操作范围和限制要求，继续沿用原有结论校验及产出版本规则。
- 「生成返工委托」和「重新委托」继承来源会话的约定；返工说明还包含可读的原要求。新任务放入委托箱，由用户开始执行，不覆盖原任务和验收历史。创建或开始的响应无法确认时，界面提示先检查委托箱及工作动态，不宣称操作已失败或自动重发。

边界：这是用户确认的任务约定，通过提示词约束执行；操作范围文本不是文件系统沙箱，不能保证工具无法访问范围外路径。现有工具权限和逐次授权照常生效。此步骤没有新增模型生成计划、计划审批、外部执行器或跨进程断点续跑；人工验收仍允许用户作出最终整体判断，不声称自动验证了所有文件与产物。

验证：`personai.test_task_contract` 使用临时数据和模拟模型覆盖创建前校验、持久保存、真实 Host/运行时与追问、重启读取、原条件合并、自动验收、返工继承及工具授权。前端测试覆盖可选表单、限长校验、原约定展示与原验收条件保留。`tools/smoke_task_canvas.py --task-contract` 通过真实 QWebEngine 按钮和 QWebChannel 完成「填写确认 → 执行 → 开始验收 → 重新加载 → 展开原约定」，断言存储、执行提示和验收条件一致，且执行阶段仅有一次模拟模型请求，不访问用户 API 或任务数据。

同时迁移 `test_multi_agent_runtime` 到当前 `task_execution` 引擎，保留历史多 Agent 的协作与控制回归。测试暴露并修复了顺序引擎在最后一个子任务结束后未先领取待处理控制命令的问题，以及重新汇总指令缺少完成/失败收尾的问题。

## 与 AutoAI-Harness 的对应关系

参考项目强调“唯一事实源、执行证据和独立验收”。在 PersonAI 中对应为：

| AutoAI-Harness 概念 | PersonAI 对应 | 状态 |
| --- | --- | --- |
| Change / task 目标 | `HarnessSpec.objective / taskContract`、桌宠委托 | 已落地目标、范围、限制与原始验收条件 |
| Project Profile / 执行配置 | `AgentTarget`、runtime adapter | 已有并复用 |
| Runner | `AgentHost`、`task_execution`、`delegation` | 已接入统一入口 |
| Context | 会话 topic、system prompt、workspace、共享资源 | 已有，继续收敛 |
| Event / evidence | `event_bus`、SQLite message/version、工具执行证据、session detail | 已落地工具摘要与空间展开 |
| Artifact | shared resources / decision cards | 已有，后续统一命名 |
| Planner 审核 | 已有用户填写的执行前任务确认；模型计划预览/批准尚未实现 | 部分基础已落地，规划审批仍待做 |
| Evaluator 独立验收 | `agent_evaluation` 记录 + 桌宠空间人工验收区 + `agent_auto_evaluation` 自动评审 | 已落地（自动验收默认关） |
| Archive gate | 档案柜按验收状态筛选、待验收计数 | 已接验收状态 |

## 明确的边界

Harness Run 的 `completed` 只表示模型执行结束。`failed` 表示执行失败。独立验收是单独的记录表 `agent_session_evaluations`，状态为 `evaluating/accepted/rejected/blocked`，只有 `accepted` 才表示通过验收。验收失败不能回写成 provider runtime 执行失败；档案柜同时显示执行状态和验收状态，执行失败与验收未通过分开呈现。

### 验收与产出版本绑定

每条验收记录保存开始验收时会话的消息版本（`execution_version`）和执行完成时间（`execution_completed_at`）。同一会话追加要求、重新执行或重新汇总后，这两个值会变化，旧记录在读取时被标为 `stale`（桌宠空间显示「待重新验收」），且不能再提交结论；只能对新产出重新 `begin_evaluation`，生成新记录。旧记录保留为历史，永不覆盖。读路径不建表、不迁移（见 `personai/test_agent_evaluation.py` 中的锁回归测试）；第一版单记录表结构在首次写入时自动迁移，旧记录版本记为 -1，恒为过期。

### 桌宠空间验收流程

发起委托（可选填写执行前约定） → 桌宠执行 → 档案柜显示「待验收」 → 会话详情右栏「任务验收」区查看交付结果、保留原验收条件并按需补充、逐条判定 → 通过 / 未通过 / 受阻。未通过或受阻时可「生成返工委托」：把原要求、上次交付结果、验收意见和补充要求组合成新委托放入委托箱，并继承原约定；由用户点击开始，不自动重试，原记录不动。桥接槽：`beginEvaluation / submitEvaluation / reworkRequest / createReworkTask / autoReview`。

### 自动验收（独立评审节点）

`personai/agent_auto_evaluation.py` 让一个模型节点对照委托要求、验收条件和交付结果给出结论，写进**同一条**验收记录（`evaluator_id=auto-reviewer`），与人工验收共用版本绑定与过期规则。触发方式两种：设置页「自动验收」开关（`autoReview.enabled`，默认关；可选 `autoReview.providerId` 指定模型）打开后，`services/auto_review_service.py` 订阅 `agent.session.finished`，根会话 `completed` 时后台线程评审；或在验收区点「让桌宠先审一遍」。

护栏：模型只能输出严格 JSON；必要条件被判不满足时 `accepted` 降为 `rejected`，有必要条件未判定时降为 `blocked`；解析失败、模型调用失败、交付文本为空一律 `blocked`，绝不误判通过。用户对当前产出已给出结论时自动验收不覆盖（`already_judged_by_user`）；反过来用户随时可「我来改判」。评审期间产出更新则结论作废（`evaluation_stale`）。同一产出只允许一次在途评审。结论通过系统通知提醒。

现有工具权限和运行时人工确认继续复用；本次没有新增计划审批或权限策略。后续新增策略应由 `HarnessSpec` 显式表达，交给运行时和桌宠控制面共同执行。手机端、HTTP、WebSocket 和 QQ 控制保持在后续阶段。

## 验证与后续

`personai.test_agent_harness` 覆盖状态投影、增量读取、Inbox 过滤与顺序、指令幂等、控制分发、能力不足的失败路径、父子事件过滤和退订。

顺序多 Agent 集成测试运行真实协调器，使用可控模型适配器验证两个子 Agent 的父会话/轮次关联、汇总持久化，以及取消父运行后子 Agent 停止且不再汇总。

桌宠流程测试经真实 `_TaskCanvasBridge → WorkspaceManager → HarnessRuntime → AgentHost → SQLite/EventBus` 在没有任何帮手的临时目录直接创建并执行委托，验证身份、执行完成、记录进入档案、追加下一轮、重复提交、增量消息、取消，以及新 Host/新桥接读取相同记录。模型调用使用可控测试适配器，数据使用临时目录，不访问真实 API。`test_chat_api_runtime` 验证后台线程的角色/记忆刷新；`test_tools_runtime` 验证桌宠工具执行仍等待人工确认。它们不替代真实模型的人工验收。

验收条件已可在发起委托时写进 `HarnessSpec`（AutoAI 的 Change 定义）。后续候选是产物与工具证据的明确关联，以及需要时再增加模型计划预览与审批。AAAAGENT 式的「任务卡确认前不发送、回执状态未知不重发」思路已在委托箱/返工流程中体现，后续若接外部执行器（Codex 等）可沿用其 receipt 版本冲突模式。DeepSeek Harness 提供运行时与 Agent 协作的参考，AutoAI-Harness 提供规划、执行证据与验收治理的参考。
