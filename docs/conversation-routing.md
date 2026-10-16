# 会话渠道路由

桌面与 QQ 共用一个 Harness 执行核心。路由负责确定消息属于哪个渠道和工作区，
检查续聊目标的归属，再把投递交给现有会话服务。

```text
ChatPanel / QQRouter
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
| `ConversationPresentation` | 表情输出选项；不影响模型或工具授权 |
| `RouteRequest` | 不可变的投递请求：原文、渠道、工作区、会话、标题、幂等键与展示选项 |
| `ChannelPolicy` | 渠道的默认标题、桌面交付、表情与确认能力 |
| `RouteDecision` | 校验后的地址、统一桌宠目标和展示配置 |
| `RouteManager` | 解析渠道、检查已保存会话的渠道/用户范围和类型 |

`HarnessRuntime` 组装一个共享的 `ConversationService` 与路由器。每个桥接仍拥有自己的渠道对象，
桌面面板各自拥有 runner，不共享正在运行的对话。服务的 `start` / `send` 包装方法也经过同一路由检查。
`RouteDecision` 只在进入 Host 时转成既有 `conversation` 字典，数据库和桥接返回格式保持兼容。

## 当前支持的行为

- `desktop`：未指定工作区的新聊天使用当前桌面工作区；续聊保持已保存的工作区。
  显式绑定某个工作区的桥接不能访问另一个工作区。桌面可以接收表情和回应工具确认。
- `qq`：须提供已由 QQ 适配器确认的 `qq:{bot}:{peer}` 范围。不同 bot、peer、渠道之间不可续聊或查询。
  范围为空或结构不完整时拒绝投递；QQ 不接受工具授权，表情选项被关闭。
- 未注册渠道直接报错，不自动落到桌面。不接受把任务会话当聊天续聊。
- 语音是桌面输入输出，识别后的文字进入同一桌面会话；没有虚构 `personai.agent.voice` 执行器。
- `study` 是业务用途，`web` 需要真实适配器。添加名字或枚举不代表这些功能已经实现。

路由地址不是身份凭据。QQ 适配器仍先校验机器人、用户和消息，继续持有原来的去重、会话绑定和发件箱。
核心调用者必须来自可信应用接线；这不是一个可以让外部调用者任意填渠道名的鉴权 API。
旧无 bot/peer 的 QQ 记忆仍按原会话隔离读取，但新路由不能用缺失身份范围的记录续聊。

适配器用法仍是：

```python
bridge = ConversationBridge(channel="qq", workspace_id="qq:bot:peer", harness=harness)
result = bridge.submit("你好", client_submit_id="qq-message-123", events=events)
bridge.submit("继续", session_id=result["sessionId"], client_submit_id="qq-message-124", events=events)
```

可信核心内部也可以提交 `RouteRequest` 到 `ConversationService.dispatch`。同一会话的重试复用
`client_submit_id`，Host 保证该轮不重复执行。首次建会话的入站去重仍由适配器负责；路由器不新增去重表。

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
