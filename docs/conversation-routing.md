# 会话渠道路由

桌宠闲聊、工作台对话与 QQ 共用一个 Harness 执行核心，并以不同渠道标记区分历史归属。路由负责确定消息属于哪个渠道和工作区，
检查续聊目标的归属，再把投递交给现有会话服务。

```text
桌宠 ChatPanel / 工作台 / QQRouter
  → ConversationBridge（绑定渠道、接收事件）
  → ConversationChannel（命令、取消、确认、桌面交付）
  → ConversationService.dispatch(RouteRequest)
       ├ RouteManager.resolve → RouteDecision
       └ AgentHost → ChatApiRuntime → 当前配置的聊天模型
```

## 类型与职责

`personai/channels/route_manager.py` 不依赖 Qt、网络或模型推理，也不创建 Host、线程或第二套会话表。

| 类型 | 职责 |
| --- | --- |
| `RouteKey` | 不可变的渠道与工作区地址 |
| `ConversationPresentation` | 兼容旧表情的展示选项；不要求模型输出标签，不影响工具授权 |
| `RouteRequest` | 不可变的投递请求：原文、渠道、工作区、会话、标题、幂等键与展示选项 |
| `ChannelPolicy` | 渠道的默认标题、桌面交付、表情与确认能力 |
| `RouteDecision` | 校验后的地址、统一桌宠目标和展示配置 |
| `RouteManager` | 解析渠道、检查已保存会话的渠道/用户范围和类型 |

`HarnessRuntime` 组装一个共享的 `ConversationService` 与路由器。每个桥接仍拥有自己的渠道对象，
桌面面板各自拥有 runner，不共享正在运行的对话。服务的 `start` / `send` 包装方法也经过同一路由检查。
`RouteDecision` 只在进入 Host 时转成既有 `conversation` 字典，数据库和桥接返回格式保持兼容。

## 当前支持的行为

- `desktop`：工作台发起的对话；未指定工作区时使用当前工作区，续聊保持已保存的工作区。
  桌面可以接收表情和回应工具确认。
- `pet`：桌宠窗口中的普通闲聊；同样使用桌面工作区、表情和确认能力，但有独立会话历史，不进入桌宠空间的工作记录。
  它和工作台对话共用桌面记忆范围，QQ 仍按 bot/peer 隔离。
- `qq`：须提供已由 QQ 适配器确认的 `qq:{bot}:{peer}` 范围。不同 bot、peer、渠道之间不可续聊或查询。
  范围为空或结构不完整时拒绝投递；QQ 不接受工具授权，表情选项被关闭。
- 聊天直接显示自然语言正文，不要求模型输出“[平静]”“[开心]”等语气或神态标签。
  桌面气泡和空间消息兼容隐藏旧回复开头的已知情绪标签，流式输出也不展示半截标签；
  用户输入、普通方括号正文和 Markdown 链接保持原样。旧会话记录不批量重写。
- 未注册渠道直接报错，不自动落到桌面。不接受把任务会话当聊天续聊。
- 语音是桌宠闲聊的输入输出，识别后的文字进入同一桌宠会话；没有虚构 `personai.agent.voice` 执行器。
- `study` 是业务用途，`web` 需要真实适配器。添加名字或枚举不代表这些功能已经实现。

路由地址不是身份凭据。QQ 适配器仍先校验机器人、用户和消息，继续持有原来的去重、会话绑定和发件箱。
核心调用者必须来自可信应用接线；这不是一个可以让外部调用者任意填渠道名的鉴权 API。
旧无 bot/peer 的 QQ 记忆仍按原会话隔离读取，但新路由不能用缺失身份范围的记录续聊。

适配器用法如下。`harness` 必须由组装方传入（应用入口把共享的 `HarnessRuntime` 交给桌宠窗口，
QQ 渠道服务按共享 Host 构造），桥接本身不再自行创建，因此渠道包不依赖 `personai.agent`：

```python
bridge = ConversationBridge(channel="qq", workspace_id="qq:bot:peer", harness=harness)
result = bridge.submit("你好", client_submit_id="qq-message-123", events=events)
bridge.submit("继续", session_id=result["sessionId"], client_submit_id="qq-message-124", events=events)
```

可信核心内部也可以提交 `RouteRequest` 到 `ConversationService.dispatch`。同一会话的重试复用
`client_submit_id`，Host 保证该轮不重复执行。首次建会话的入站去重仍由适配器负责；路由器不新增去重表。

## 工作台图片与连续对话

工作台支持粘贴图片，只有图片也可发送。上传后先保存图片对象，消息及运行中的补充指令只持久化附件引用。
历史消息按需加载缩略图，点击可查看大图；重新打开会话仍从附件存储读取。图片丢失、损坏或读取失败时显示错误和重试入口。
旧版本已经保存附件引用的消息同样可以显示；未保存过的图片无法从文字记录恢复。

运行中的 `chat`、`agent`、`task` 会话通过持久指令队列接收补充文字或图片，工具循环在检查点消费，
图片引用随指令进入模型上下文和消息历史。当前模型请求不会因为发送补充内容而立即中断。
会话结束后，下一条输入在原会话开启新回合；运行中和结束后的输入框共用草稿，状态变化不清空尚未发送的内容。
Enter 发送，Shift + Enter 换行，中文输入法选词不触发发送。旧多人协作记录仍保留原文字续接方式，暂不支持图片续接。

普通聊天无需结果验收。任务的结果验收是详情中的可选操作，不影响继续发送消息；
计划审批和工具授权分别约束执行计划与具体操作，不是聊天轮次之间的验收步骤。

## 读取较大项目与失败后继续

工作台的文件读取达到本轮工具请求上限时，原会话显示“继续执行”；接口或工具协议失败显示“在此会话重试”。
点击后在同一会话追加新的尝试，旧错误、图片和执行记录保留，不再默认新建重试任务。
重试使用原始要求、用户补充和已记录的工具结果摘要继续；摘要不能替代完整文件，模型需要时仍可重新读取。
已经执行过的文件写入或外部操作不会由系统自动重放，仍按工具权限与确认规则处理。

“处理过程”默认只显示读取文件数量、检索次数和最新动作。展开可查看按尝试和动作归组的路径、状态与结果摘要；
旧失败提示默认折叠。该视图基于实际执行记录，不补造模型的内部推理。
`HarnessRuntime.send(run_id, command_type="retry_turn", content=turn_id, client_submit_id=...)`
为可信核心提供相同重试入口；`content` 是待续接的最新回合 ID，而不是新的提示词。

## 与参考实现的关系

- [MaiBot RouteTable](https://github.com/Mai-with-u/MaiBot/blob/bac9090758668098003d59642b607fb0f1b77337/src/platform_io/routing.py)
  将渠道地址与收发驱动绑定，并按更具体的地址优先匹配。本项目参考类型与职责划分，
  只有两个实际渠道，暂不引入多个驱动之间的优先级和模糊匹配。
- [nekro-agent BaseAdapter](https://github.com/KroMiose/nekro-agent/blob/e3f0a46da5cf2caa228baa461b9600165a265725/nekro_agent/adapters/interface/base.py)
  定义平台能力，消息服务按适配器回传。适配器目录的存在不能单独证明其模型路由设计。
- [mu swarm.routing](https://github.com/qybaihe/mu/blob/2dfd59ca9cc71d45b289b0d91cc95254de73f3b6/packages/kyrn-judge/src/decisions/swarm-routing.ts)
  为子任务选择角色、模型强度和思考级别；其 `config.ts` 的 `routes` / `tiers`
  则选择判定后端。这两者与桌面/QQ 收发路由是不同职责。

模型选择继续在运行时解析已有 provider 配置。Laya 是可选判定模型，不是渠道、消息发送者或协议；
本轮没有增加 `laya://`、HTTP 服务、自动模型切换或 token 压缩。之后的模型选择策略和上下文预算应
接在 Harness/Runtime 请求准备阶段，避免把平台身份、模型档位和语音设备混进同一个枚举。

## 验证

以下独立测试与验证脚本仅留本地，全新克隆不含这些文件；执行前提见 [开发规范](development-standards.md#6-按影响范围验证)。

```powershell
uv run --locked --extra full tools/run_tests.py tests.test_route_manager tests.test_conversation_bridge tests.test_conversation tests.test_qq_channel tests.test_conversation_memory tests.test_usage_boundaries
```

新增测试使用真实 Host/SQLite、临时数据和模拟模型，验证跨渠道/联系人拒绝、旧会话范围、重复续聊幂等、
模型选择保持原配置及无 Laya 推理。既有桌面确认、语音确认、取消、重试和 QQ 投递回归继续运行。
