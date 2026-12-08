# 内置服务插件

PersonAI 的无 Qt 服务插件宿主已接入模型协议、记忆学习两个内置插件，以及 QQ、游戏陪玩两个可选的第一方插件（[0013](decisions/0013-first-party-optional-plugins.md)：核心在它们缺失时照常运行；它们通过 `PluginContext.contribute_tools` / `contribute_channel` 登记工具与渠道规则，停用时撤回）。应用启动、QQ 设置保存、模型请求和退出清理共用同一个宿主；QQ 是否启用仍由现有设置决定。

当前已完成服务插件契约、QQ 适配、统一 ModelService 和 A2 后台记忆任务迁移；语音、感知和界面的完整生命周期仍待迁移。现有 [MCP 工具插件](plugins.md) 继续使用原来的安装、信任、发现和调用路径；社区 HTTP 事件服务通过 MCP 扩展协议接收任务状态并回报到后台插件卡片，见[社区事件服务](plugins.md#社区事件服务)。进程内服务插件宿主只接受主程序显式注册的受信任实现，不扫描或导入第三方 Python 包。

## 启动、停用与重试

桌面首帧之后，`ApplicationPluginService.start_background()` 投递启动请求，专用工作线程先启用记忆学习，再处理 QQ 启停；关闭 QQ 不影响记忆服务。连续保存 QQ 设置的待执行重启请求合并为一项，每次执行重新读取设置；不会在 Qt 线程等待网络连接或 QQ 线程退出。

QQ 关闭时只读取不含口令的启用状态，不构造渠道工作线程、不为 QQ 解析宿主服务，也不打开 QQ 数据库或加载 WebSocket 连接依赖。启用时创建一个 `QQChannelService`，先登记清理函数，再启动线程。

停用顺序为停止接受新资源、注销订阅、等待已接纳的短回调结束、逆序清理资源。QQ 工作线程退出时继续等待已开始的后台收发和回执写入完成。单次等待超时会留下 `cleanupPending`，保留停止信号，禁止新实例覆盖旧实例。清理完成后再次保存设置可重试；不报告虚假的停用成功。

关闭 QQ 连接沿用原有会话语义：已进入 AgentHost 的对话任务仍由 Host 管理，在桌宠空间可查看或取消。最终回复仍可写入持久 outbox，下一次启用继续处理；不会为了更换连接另建一套会话状态。重复入站消息仍由现有 QQStore 去重。

应用退出先封闭模型服务获取与 QQ 重启入口、清除待处理重启并停止 QQ，再关闭任务运行时，由插件宿主停止记忆任务，最后停用模型协议插件。已退出后到达的延迟启动请求会被拒绝。

## 调用模型与管理协议

组合入口提供 `providers/model_service.py` 的共享 ModelService。默认 Host 的聊天运行时按轮通过解析函数取得服务，规划、项目精读和技能审查由调用方传入；其余调用方暂用过渡入口 `services/model_access.py` 的 `get_model_service()`，`providers` 包本身不再反向导入应用装配。每次解析都经过插件生命周期，停用后新请求会被拒绝。业务模块使用 `complete_chat_result`、`complete_chat`、`stream_chat`、`test_connection` 或 `list_models`。聊天与工具循环、规划、记忆抽取与摘要、学习、QQ 表情分类、视觉摘要及管理页检查均使用此入口。配置选择在 `providers/model_config.py`，HTTP 与重试实现留在内部 `providers/requests.py`。

`builtin.model-providers` 注册 `openai`、`openai-responses`、`anthropic` 三个协议适配器。配置列表中的服务商条目仍是数据，每新增一条配置不会创建插件或后台线程。首次模型请求或依赖它的内置服务启动时启用协议插件；构造宿主、读取配置和注册协议都不访问网络、不启动 QQ、不加载模型。QQ 和记忆插件声明依赖模型协议插件，模型调用本身不依赖 QQ。

```python
from personai.plugins.core_services import MODELS

# 在声明了 host.models 依赖的插件 start(context) 中取得服务，
# 将 complete_chat 传给后台业务；不要在普通业务函数中解析全局宿主。
models = context.require(MODELS)
```

每次调用复制模型配置和消息、工具参数。设置切换影响下一次解析默认配置的请求；已经开始的请求及其重试保留原模型、协议、凭据和用量归属。显式传入的模型配置保持固定选择语义。用量仅在统一请求出口记录一次，视觉摘要只标注 `vision` 来源。

工作台和桌宠通过 `ModelService.stream_chat_result` 接收 Chat Completions 工具回合。正文可逐段显示，模型完成输出后才校验并执行结构化工具调用。进入工具执行或用户追加要求时，界面会清除当前预览，最终答复照常进入会话历史。仅提供普通补全的适配器，以及明确拒绝流式参数的接口，使用普通工具补全。

模型请求和网页抓取复用进程内的默认 TLS 证书上下文，减少多轮调用中重复加载证书的耗时。默认 CA 文件变更后会重新加载。通过 `SSL_CERT_FILE` 或 `SSL_CERT_DIR` 指定的证书按次读取，沿用原有校验与代理规则。

插件停用会封闭请求入口，通知在途补全、流式回复和模型列表读取取消，并有界等待请求结束。请求从流式回调内部触发停用时不等待自己；宿主保留清理状态，等请求退出后重试清理。清理未完成时禁止替换协议或重新启用。已停止或启动失败的插件不会因普通模型请求自动复活，需要宿主显式启用。

`ModelService.status()` 提供 `accepting`、`activeRequests` 和已就绪的协议名；不返回地址、凭据或提示词。`accepting` 仅表示生命周期允许请求，不证明某个模型服务地址连通。单个协议的注册租约只取消该协议的请求；过期清理不能删除新注册。模型列表维持禁止重定向、总超时和响应大小限制。

`list_models` 继续返回模型 ID。管理页通过 `list_model_catalog` 在同一次列表请求中拿到模型 ID 及可选的总上下文窗口；没有明确窗口的模型仍出现在列表里。

## 读取记忆与提交后台工作

`AgentHost.memory_service` 与 `ContextService.memory` 是同一个 `MemoryService`。`builtin.memory` 通过 `host.memory` 取得该实例，并注入共享模型方法、主人资格解析及本次启用的取消信号。构造不读配置、不启动线程、不联网；插件激活也不发起推理，原有自动摘要、自动记忆、习惯学习开关保持有效。

| 方法 | 行为与返回 |
| --- | --- |
| `recall_context`、`summary_context` | 读取范围内的既有上下文；服务未启用时返回空；读取摘要不触发生成 |
| `request_summary` | 按原门槛提交摘要，保留近期历史排除、专用模型和 revision CAS |
| `submit_completed_turn` | 从已持久化轮次读取正文及身份；只有桌面和已配置主人 QQ 私聊能学习 |
| `status` | 不可变快照，包含启用代次、在途工作及最近 256 项结果，不包含正文或密钥 |
| `cancel(session_id)` | 取消指定会话的在途记忆工作，返回匹配数量；已提交的写入不会回滚 |
| `wait_idle(timeout)`、`stop(timeout)` | 秒为单位，默认 2 秒有界等待；仍有线程或提交锁未释放时返回 `False` |

提交结果使用 `MemorySubmission` 区分 `accepted`、`duplicate`、`busy`、`disabled`、`unavailable`、`invalid_source`、`cancelled`、`cooldown` 和 `not_ready`。摘要与学习各最多两个线程，不另建无界等待队列。失败记录异常种类并保留 300 秒退避；学习某一步失败后，其他独立步骤仍可继续。

资格规则位于 `agent/learning_policy.py`，传入主人命名空间，不依赖 QQ 传输模块。情节归纳通过注入的资格检查访问可信会话；群、好友和子会话不能进入主人学习路径。事实、习惯、摘要的模型方法显式注入，原 `summary.start/shutdown/context` 与 `conversation_learning.start/shutdown/schedule_*` 已移除，调用方必须使用服务，不保留旧路径转发。

服务锁统一管理任务和短写入提交，模型请求在锁外执行。停用先封闭接纳、发送取消，再有界等待；已进入提交临界区的写入可以完成，停止返回成功后没有旧任务继续写入。超时保留 `cleanupPending`，阻止下一次启用覆盖旧任务；依赖的模型协议也不能提前停用。来源删除、主人变更、设置变化或数据根变化会在写入前复核，持久化目标固定为原目录。跨数据库的来源检查与 JSON 写入不是分布式事务；并发删除已提交事实的清理仍按既有删除语义处理。

原 `long-term.json` 的提取收据及 SQLite 归纳租约保留。网址新增 `urlCaptureReceipts`，习惯新增 `learningReceipts`，按来源轮次与步骤去重；新字段缺失时按旧结构读取。收据与对应内容在同一次原子写入保存，重复启停不会重新累计同一轮次。旧版本不了解这些新收据字段，回退旧程序后不保证跨版本去重，应保留正常数据备份。

本批管理自动摘要、事实抽取、习惯学习和情节归纳。情节记录、向量索引及本地 embedding 子进程沿用现有职责；日记生成仍有全局模型 getter，后续随其实际调用入口迁移。长事实与习惯提示词继续受原配置控制，停用后台插件不会删除已经保存的数据。这里没有新增通用调度器、第三方执行权限或 OS 隔离。

## 契约与代码位置

| 入口 | 职责 |
| --- | --- |
| `plugins/contracts.py` | 不可变清单、API 版本、插件版本和依赖声明 |
| `plugins/services.py` | 带版本的服务键、惰性宿主服务、注册租约 |
| `plugins/context.py` | 本次启用的服务访问、订阅、取消信号和资源归属 |
| `plugins/host.py` | 启停、依赖顺序、失败回收和禁止重复启用 |
| `plugins/official.py`、`official-plugins.json` | 官方插件（QQ、Gal）按随程序目录核对后以 `personai_official.<名>` 载入（0014） |
| 根目录 `plugins/qq/plugin.py`、`plugins/gal/plugin.py` | QQ 渠道实例与 Gal 工具的启停适配 |
| `plugins/builtins/memory.py` | 记忆任务的模型依赖、激活与有界停止 |
| `agent/memory_service.py`、`learning_policy.py` | 后台任务、来源资格及取消提交边界 |
| `plugins/builtins/model_providers.py` | 内置协议注册、请求取消及清理租约 |
| `providers/model_service.py`、`registry.py` | 统一模型调用、请求快照和协议生命周期 |
| `services/plugin_host_service.py` | 应用唯一装配入口、后台启停和状态查询 |

插件 API 当前为整数版本 `1`，不匹配即拒绝。插件实现版本使用三段非负整数，例如 `1.0.0`；本阶段不支持预发布标签或任意版本表达式。依赖用 `PluginDependency` 声明最低版本及可选的排他上界；缺失、版本不符、循环依赖在任何插件启动前拒绝。依赖先启动，关闭顺序相反；依赖未启用时消费者不启动，消费者未清理完成时提供方保持存活。

服务使用 `ServiceKey[T](name, version=1)`。同名同版本不允许重复注册，不匹配的版本不能被解析。注册返回的租约只撤销本次绑定，过期租约不能删除后来替换的服务。

应用惰性注册五个宿主服务：

| 服务键 | 实际对象 |
| --- | --- |
| `host.agent` | 原有 `get_agent_host()` 返回的唯一 AgentHost |
| `host.context` | 同一 AgentHost 持有的 ContextService |
| `host.policy` | 原有 `get_policy_engine()` 返回的 PolicyEngine |
| `host.models` | 当前应用共享的 ModelService |
| `host.memory` | 同一 AgentHost 持有的 MemoryService |

没有新建第二个 Host、权限引擎或记忆上下文服务。QQ 声明需要 `host.agent`，并将该实例传给既有 Harness/ConversationBridge。服务清单只决定适配器可通过 Context 解析哪些服务；它不批准模型工具，也不改变 QQ 群和好友的权限过滤。

## 接入下一个受信任内置插件

实现 `start(context)` 和 `stop(context)`，在应用装配处显式注册清单与对象。`start` 应快速返回，把长期工作交给可停止的工作线程。创建连接或任务后，在开始使用之前用 `context.own(name, close)` 登记幂等清理函数。

清理函数必须有界等待实际工作结束；返回 `False` 或抛异常代表未完成，宿主保留它供下一次停止重试。`stop` 在已登记资源清理后执行，也可能在启动只完成一部分时调用。停止失败不能通过重新启用绕过。

使用 `context.provide()` 只能登记插件自身命名空间的服务；使用 `context.require()` 必须声明服务需求，访问另一插件的服务还必须声明提供方依赖。不要从插件替换宿主服务或复制会话状态。

`context.subscribe()` 接收现有 EventBus 的短同步观察回调。停止后，即使发布者已复制订阅列表，旧回调也不会再被接纳；已接纳回调处理独立的事件副本。耗时联网、推理和学习应由插件自己的有界任务及清理函数管理。订阅只观察事件。

配置沿用所属领域的加载、字段校验、存储及版本冲突检查。资源上下文不会另存一份 QQ 配置，也不会将凭据写入插件状态。

## 工具调用前的规则

[`BeforeToolCall`](decisions/0026-before-tool-call.md) 允许受信任的进程内服务插件在工具派发前加规则。宿主为指定插件授予具体工具名，插件在 `start()` 中登记。以下示例给文档保存加一道确认：

```python
from personai.plugins.contracts import PluginManifest
from personai.tools.hooks import BeforeToolCallDecision


class DocumentReview:
    def start(self, context):
        context.before_tool_call("save_document", self.review)

    def stop(self, context):
        pass  # 宿主撤回 Hook。

    def review(self, call):
        if str(call.arguments.get("filename", "")).startswith("draft-"):
            return BeforeToolCallDecision(confirm="请核对草稿文件名。")
        return None


plugin_host.register(
    PluginManifest("document-review"), DocumentReview(),
    hook_tools=frozenset({"save_document"}),
)
```

- 返回 `None` 保持原调用；返回 `deny="原因"` 停止调用和后续 Hook；返回 `arguments={...}` 提供最终参数，也可以同时附上 `confirm="原因"`。每个插件对同一工具只能登记一次。同一工具按插件 ID 顺序处理，回调只获得工具名和独立参数副本。
- 宿主用最终参数重新校验和审批，合并既有审批与追加确认；没有审批入口就拒绝。插件不能改工具名、调用 ID、`sandbox_permissions` 或 `justification`，也不能代替用户批准。`ask_user`、`activate_tool`、市场插件与 MCP 不接入此接口。
- 整条 Hook 链最多等待 500 毫秒。超时、异常、非法返回或回调仍被占用时拒绝本次工具调用。轮次取消或在途回调被撤回时丢弃迟到结果；停用后的新调用不再经过该插件。Python 线程可能仍在运行，所以回调必须短小，无 I/O、无副作用，确认和否决文字不要包含凭据。
- 轮次日志的 `tool_call.data.hooks` 保存插件 ID 与动作。最终参数摘要和未执行原因沿用工具证据；插件异常原文不进入该日志。

## 状态与限制

QQ 现有 `state/error/running` 表示渠道连接状态；附加 `plugin` 字段给出生命周期状态、版本、清理是否未完成，`restartPending` 表示尚未开始执行的重启请求。插件处于 `running` 只代表启动方法完成，不保证 QQ 已认证连接；应继续查看渠道状态。

后台“服务状态”页的记忆服务卡片来自 `ApplicationPluginService.memory_status()`：生命周期状态、是否接收新任务、进行中的任务数和最近失败次数及异常种类，不含会话 ID 或正文。启动失败显示 `memory_lifecycle`；下一次后台启停（例如保存 QQ 设置或重启应用）会重试，清理未完成时仍禁止重新启用。Host 提交学习任务时出现的读取异常记为 `unavailable`，不影响已持久化轮次的完成状态。

服务插件代码属于受信任的进程内代码。Python 线程无法被安全强制终止，宿主不能保证中止忽略取消的任意第三方实现。当前清理保证依赖内置适配器遵守有界停止契约；不提供 OS 沙箱、不开放热替换代码，也不将“清单声明”视作安全隔离。MCP 受管进程限制仍由现有 ExecutionBackend 执行。

后续逐步迁移语音和感知服务的生命周期，再评估其他 Hook 触点与受控 Subagent 定义。Embedding、ASR、TTS 和外部 Runtime 的模型调用暂不属于此 LLM 协议服务。持久权限规则及权限 UI 可以独立推进，不是本阶段启用插件生命周期的前置条件。

A2 的交付范围及下一批 A3 的依赖与验收清单，见 [后续架构实施档案](architecture-next-steps.md)。

## 异常主动提醒

2026-12-07 接入官方插件健康声明，首个调用方为 QQ 渠道。插件宿主持有 `HealthMonitor`，随桌面和无头服务启动，在停止入站及退出时停止采样。采样仅读取内存和本地状态，不额外调用模型或联网探测。

同一故障只通知一次，后续错误说明更新到现有记录。明确的账号离线或认证失败在采样后立即确认，普通连接错误经过 30 秒确认，恢复需连续健康 15 秒。重连中的未知样本保留首次故障时间，下一次明确失败才能确认告警。状态读取失败保留上次异常并标记过期。主动停用和卸载撤回异常。

桌面通过已有系统通知偏好控制提醒，点击通知打开本机插件设置或服务器的对应后台页。服务器连接失效由本机独立判定，令牌失效引导处理连接配置。桌宠的服务器窗口显示当前异常并提供处理按钮，后台服务状态页每 5 秒刷新并保留已有内容。

认证的 `workbench/pet-status` 响应增加可选 `health`，包含 `checkedAt`、`incidents` 和 `recent`。服务发布 `service.health.changed` 通知客户端刷新快照。旧版服务缺少健康字段时，桌面仍可同步桌宠基本状态。断网及健康字段无效均不能推断服务恢复。进程重启后重新采样，历史恢复通知不会在新客户端重复播放。

## 验证

本地回归使用合成配置、临时数据库和模拟服务，验证依赖解析、失败回滚、过期资源失效、在途回调排空、停止超时、并发重启合并及退出后拒绝启动。QQ 集成回归使用本机 OneBot 模拟服务，验证重连、停用、再次启用时连接不重叠，重放消息不重复回复，发送回执持久化。

模型回归使用模拟 HTTP，覆盖三种协议、用量记账、配置切换、重试快照、并发首次启动、在途请求取消、清理超时及过期租约；包括从流式回调停用和启动期间退出的竞争场景。

记忆回归使用临时 SQLite/JSON 和模拟模型，覆盖真实会话摘要、候选记忆、隔离、并发上限、跨实例去重、来源删除、项目或数据根切换、停止超时、重启限制与迟到结果拒绝。

这些验证不登录真实 QQ、不调用真实模型，也不读取真实聊天数据。源码改动在下次启动应用时生效，实际 QQ 连接仍取决于本机接入端及现有设置。
