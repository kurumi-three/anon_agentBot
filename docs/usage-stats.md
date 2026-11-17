# 模型用量统计

2026-09-25：桌宠空间新增「用量统计」页，统计每次模型调用的 token 与估算花费。

## 维护入口

同日整理后，调用记录、数据规则、存储和报表各有单一入口：

| 模块 | 职责 |
| --- | --- |
| `personai/metrics/usage.py` | `usage_source` 标记来源和会话；`record_call` 统一解析、估算并记录一次调用 |
| `personai/metrics/usage_values.py` | token 字段归一化、纯文本估算和单价校验；不依赖数据库或界面 |
| `personai/metrics/usage_store.py` | `usage.db` 的建表、写入、保留期清理和只读游标 |
| `personai/metrics/usage_stats.py` | 按日、模型和来源聚合，匹配单价；供空间桥接读取 |
| `personai/metrics/model_prices.py` | 原厂标价：随包价表 `model-prices.json`、按名字匹配、阶梯价、后台每日刷新与美元汇率 |
| `personai/providers/balances.py` | 余额卡片：官方服务按地址识别、中转站探测、访问令牌查账户、一分钟缓存与上次读数 |
| `personai/metrics/reporting_time.py` | 仪表盘、用量页和日记共用的凌晨 4 点日界线 |

日常模块只标注来源，经 `ModelService` 调用模型，由内部请求出口调用 `record_call` 一次。
主程序与视觉摘要共用该出口以及同一套归一化和估算规则。
原有 `usage.record`、`usage.parse_usage`、`usage.usage_overview` 等公开入口仍可调用。
数据库文件及表结构兼容已有记录，不需要迁移或清空用量。

## 记录什么

已收到成功 HTTP 响应的 `/chat/completions` 调用结束后记一行：来源、会话、provider、模型、输入/输出/缓存命中/
推理 token、是否估算、是否流式、状态、耗时、时间。**只记用量，不记提示词与回复正文**。

- LLM 请求通过 `ModelService`，内部 `providers/requests.py` 统一记录非流式与流式用量；
  屏幕感知的 `summarize.generate_summary` 同样使用该服务，只标注 `vision` 来源，不再单独记第二笔。
- 来源靠 `usage.usage_source("diary")` 这类上下文标注，不靠改每个函数签名。新线程不继承
  上下文，漏标的调用落进 `other`——仪表盘上看到 `其它` 就说明有新调用忘了标注。
  桌宠闲聊和工作台对话共同归入 `desktop`。现有来源：`desktop` `qq` `task` `diary` `memory` `study` `evaluation` `skill`
  `automation` `vision` `other`。
- 库是独立的 `usage.db`（`llm_usage` 表），不放进 `agent-sessions.db`：会话会被
  `prune_old_sessions` 按龄级联删除，而用量属于账单历史，不该跟着会话消失。
  超过 400 天的行在写入时清理，每个进程、每个数据库至多每 24 小时清理一次。
  长期不退出程序也会继续清理；不再只在进程第一次写入时执行。

连接尚未建立就失败、HTTP 4xx/5xx 拒绝、两端 token 都为 0 的记录不计为消耗。
HTTP 已成功响应后断流，会按已收到的内容记录一次 `error`；主动停止记 `cancelled`。
非流式成功响应若带有用量但内容格式不可用，仍保留用量并标为 `error`。
服务器已接受的流式请求不会因为连接类异常再次发出，避免重复补全和计费。
这份记录用于观察模型消耗，不是全部 HTTP 尝试日志，也无法替代供应商账单。

## 拿不到用量时

端点不回传 `usage`（部分兼容网关、流被用户中途停掉）时按字符数本地估算并标
`estimated=1`，仪表盘旁注明「N 次为本地估算」。

估算只包含消息文字、已收到的工具参数以及请求携带的工具描述。
视觉请求的图片/Base64 不当作文本 token；图片本身的真实用量和未收到的推理内容
无法靠字符数估计，端点不回传时不计入。前端会说明这一限制。
整理前已记录的估算值不自动重算，因为记录没有保存原始截图或提示词。
末条 SSE 用量消息即使缺少结尾换行，也会被读取。

流式请求默认带 `stream_options.include_usage`（DashScope、Ollama 不带就完全没有用量）。
少数端点（如 Mistral）会 400 拒绝这个字段：这时去掉字段重发一次，
**只有重发成功才记住该地址**，避免把「上下文超长」之类的 400 误判成永久不支持而白丢统计。
非流式请求一律不带该字段——DeepSeek 对非流式带 `stream_options` 直接 400。

用量字段按端点形状归一化：OpenAI 的 `prompt_tokens_details.cached_tokens`、
DeepSeek 的 `prompt_cache_hit_tokens`、Kimi 的顶层 `cached_tokens`，以及
Anthropic 中转的 `input_tokens/output_tokens + cache_read_input_tokens`
（后者要加回缓存读才是总输入）。推理 token 只单列展示，不重复计费——它已包含在
`completion_tokens` 里。

## 花费

不需要手填单价。做法照 [magpie](https://github.com/yetone/magpie)（`internal/catalog`）：
每次调用按**模型原厂的标价**估算，价格来自 [models.dev](https://models.dev)（MIT），美元/百万 token。

- **价从哪来**：只取 models.dev 里「模型原厂自己的 API」那一家（`deepseek`、`xai`、`alibaba-cn` 等：
  provider id 等于 `canonical_model_id` 的厂商，或厂商加地区）。中转站的价表不用，所以走中转站的调用
  按原厂价估算，页面写「≈ 标价」。
- **匹配**：模型名去掉路径、Bedrock 地区前缀后比较；也认 `canonical_model_id`、点和横线互换、
  快照日期后缀（`-1017`）、窗口标记（`[1m]`）和中转站的频道前缀（`claude-deepseek-v4.1-flash`）。
  两家原厂给同一名字报不同价时不认任何一家。$0 的条目（免费额度）不算标价。
- **阶梯价**：整次请求按其输入（含缓存）所在的最高一档计价，和 models.dev / magpie 一致。
- **换成人民币**：汇率取自 open.er-api.com，12 小时更新；还没取到时按 7.2 估算，总价悬停处会注明。
- **被换模型**：回复里的模型确实是另一个（见「回复模型」一节）时，按实际回答的模型计价。
- **倍率**：「设置 → 模型」里每个服务可填「标价倍率」（中转站的 0.5 倍等），标价乘它。
- **自填单价**（可选，元/百万 token）：填了就用它、不乘倍率，用于原厂价表里没有的模型或包月折算。
  缓存命中留空按输入价算。
- **找不到价**的调用不计入花费，页面显示「—」并注明次数，不显示成 0 元。

价表随包附带一份（`personai/metrics/model-prices.json`，`tools/model_prices.py` 生成，只留原厂条目，
约 30 KB）。打开用量页时若数据目录 `cache/` 里的副本超过一天，后台线程从 models.dev 取新的；
读取从不等网络，取失败 30 分钟内不重试。`PERSONAI_PRICE_REFRESH=0` 关掉刷新（本地测试套件默认如此）。

价格在读取时套用，所以价表更新、改倍率或改单价都会重算历史金额，页脚有说明。
缓存命中的输入只按缓存价计一次，不会既算缓存价又算输入价。NaN、无穷大和负单价会被过滤。

## 余额卡片

用量页顶部每个账户一张余额卡，做法照 magpie（`internal/provider/balance.go`、`balance_probe.go`）。
同一地址和密钥的多个模型服务合并成一张。停用的、没有密钥的、本机或内网地址的服务不查。

- **官方服务按地址识别**，用服务的 API Key 问它自己的余额接口：DeepSeek（`/user/balance`，人民币和美元
  分别列出，有赠送额时拆成赠送 / 充值）、Kimi（`.cn` 元 / `.ai` 美元）、OpenRouter（额度减已用）、
  硅基流动（该接口已于 2026-08 停用，卡片说明去控制台看）、阶跃、智谱与 Z.ai（Coding Plan 地址不查）、
  魔搭（魔粒）、AiHubMix。
- **中转站自动探测**：先 sub2api 的 `/v1/usage`（`remaining`，美元），再 new-api / one-api 的
  `/api/usage/token`（`data.total_available`，new-api 额度 500000 = 1 美元）。答过的接口记一天，
  都没有的记六小时、期间不再问，也不出卡片。
- **不限额度的令牌**：new-api 令牌设成不限额度时，按令牌查到的剩余没有意义（常为负数）。有的站会在同一回复里附上
  账户额度（`user_quota`），就显示它；否则卡片提示到「设置 → 模型 → 余额查询」填该站的**访问令牌和用户 ID**，
  改问 `/api/user/self`（`data.quota`，带 `New-Api-User` 头）；该地址不存在时再试 sub2api 的
  `/api/v1/user/profile`（`data.balance`）。访问令牌和 API Key 一样加密保存（Windows DPAPI，
  `balance-secrets.json`），不写进 `model-providers.json`，界面也不回显。
- 请求都是对服务自己的地址（或厂商文档里的余额地址）发 GET，10 秒超时，不跟随重定向；唯一例外是同一地址末尾
  加斜杠的跳转（有的中转站把 `/api/usage/token` 301 到 `/api/usage/token/`）。
- 结果缓存一分钟，页面的「刷新」会强制重查；保存服务设置后也会重查。超时、429、5xx、连不上时显示上次查到的值
  并注明时间，密钥被拒（401/403）则直接报错。读数缓存在数据目录的 `cache/balances.json`，
  探测结果在 `cache/balance-probes.json`（按地址和密钥的摘要记录，不含密钥本身）。
- 桌宠空间经 `providerBalances` 槽在后台线程查询，结果从 `balancesReady` 信号带请求号回来；
  管理后台经 `GET /api/v1/admin/balances`。

## 读路径

聚合只读，库或表不存在时返回零值结构。`usage_store.read_records` 使用 `mode=rw`
打开已有 WAL 数据库并设置 `PRAGMA query_only`，拒绝创建缺失文件；
**不执行 DDL、不写入记录**。锁冲突或数据库损坏向上传递，让页面显示读取失败，避免伪装成 0 次调用。

首条记录时间与当前时间窗口在同一读取快照内查询；逐行读取并累加到日/模型/来源桶，
不再 `fetchall()` 把窗口内每次调用全部复制到 Python 列表。
日界线由 `reporting_time` 提供，用量报表不再导入仪表盘的私有函数。

`usageStats` 与 `dashboardStats` 一样按需拉取，不进 150ms 防抖快照。

写入走 WAL、单行插入、写完即关连接，且**失败只写日志**：记账出错不能影响模型调用本身。
调用方在模型调用返回后才记，因此这一行不会拖慢首字延迟。
报表仍是按需同步查询；本次减少明细内存占用，没有把 Qt 桥接改为后台查询或增加轮询。

## 验证

`tests.test_usage` 与 `tests.test_usage_boundaries` 使用临时 SQLite 和模拟 HTTP，
覆盖字段解析、价格匹配、视觉估算、工具描述、SSE 末帧、取消/断流只记一次、
写入失败不影响回复、读失败不上报假零值、数据库重建、持续保留期清理，以及
真实 AgentHost 工作线程中 desktop/qq/task 的来源与会话归属。

## 前端

侧栏「工作记录」组内的「用量统计」页（`ui/src/components/UsagePage.tsx`）：
4 张 KPI（花费、输入、输出、调用次数）、Token 折线、每日花费折线、按模型表、按来源占比条。
按模型表的每一行在有记录时写出回复自报的模型名（「实际回答：deepseek-ai/DeepSeek-V4.1-Flash-1017」，
最多两个，悬停看各自次数），不论是否被换；真的换成了另一个模型时另有一行警告。
11-16 之前的记录、或不在回复里报模型名的服务，没有这一行。管理后台的用量页显示同样的内容。
纵轴刻度用 `compactTokens` 写成「30万」，因为原来只画消息数的 `LineChart`
左留白放不下六位数字。
