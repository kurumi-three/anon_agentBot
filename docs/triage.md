# 消息分诊（Message Triage）与本地决策层

**状态**（2026-09-22）：已接入桌宠聊天面板 `chat_panel` 与 Agent API / 桌宠空间的 `chat_api`
两条运行时；启动时后台预热；默认关闭，用户机器已开启（`decision.enabled = true`，
检查点 typed-decisions）。

## 它做什么

本地判别模型（Laya，BERT 类编码器，非自回归）站在主模型前面，用一百多毫秒判断
每句话要不要联网、看屏幕、翻工作区。结果只影响两件事，用户完全看不到：

1. **收窄工具表**：模型确信用不到某组工具时，本轮不把这组 schema 发给主模型（省 token、少误触）。
2. **加一行提示**：模型确信需要某组工具时，在 system 末尾注入「本轮判断：需要联网查最新信息」，
   让主模型直接去做，而不是先反问「要我查一下吗」。

只做「收窄 + 提示」不做「拦截」：分诊模型零样本不够准，让它有一票否决权会把真需要的工具
藏掉；让它只在高置信时发言，错了代价也很小。

## 配置

`app-config.json` 的 `decision` 节，设置页「桌宠工具 → 消息分诊」开关对应 `enabled`：

| 键 | 默认 | 说明 |
|---|---|---|
| `enabled` | `false` | 总开关；关着、没装依赖、加载失败、推理异常，行为与不分诊完全一致。环境变量 `PERSONAI_DECISION_ENABLED=0/1` 可强制覆盖（测试模块用 0 避免加载模型） |
| `model` | `typed-decisions` | 检查点：`typed-decisions`（843MB，分诊实测误提示 0 次）/ `multilingual`（644MB，误提示 8 次）/ `english`（不适合中文） |
| `device` | `auto` | `cpu` / `cuda` / `auto` |
| `log` | `true` | 每次决策写一行 JSONL 到 `.personai/logs/decisions.jsonl`，是将来微调的数据集 |

依赖单独装：`pip install -r requirements-decision.txt`（CPU 版 torch 即可）。
首次运行从 Hugging Face 拉权重，经代理可能要几分钟；之后加载约 20-50 秒，需在启动时后台预热。

## 零样本表现（20 句中文，CPU）

| 检查点 | 该保留的没被摘掉 | 误摘 | 误提示 | 单句中位耗时 |
|---|---|---|---|---|
| typed-decisions | 19/20 | 1 | 0 | 148 ms |
| multilingual | 18/20 | 2 | 8 | 148 ms |
| english | 15/20 | 5 | 0 | 不适用中文 |

样本只有 20 句，只能说明方向，不能当结论。典型表现：
「今天天气怎么样」→ 保留全部；「你好呀」「讲个笑话」→ 摘掉联网和工作区；
「帮我看看这段代码为什么报错」→ 摘掉联网、保留工作区；「英伟达现在股价多少」→ 摘掉屏幕和工作区。

**typed-decisions 的概率很保守**，20 句里全部落在 0.05 到 0.66 之间，所以它几乎不会越过
0.75 的提示门槛，实际起作用的是「收窄」而不是「提示」；闲聊句能摘掉两到三组工具，
真需要工具的句子基本保留全部。摘除门槛为此设为 0.2（0.25 会误摘「这段代码为什么报错」的工作区）。

在真实聊天面板调用链上（含构建 state 和日志）每句约 300 到 450 ms；带两轮历史时概率整体
上浮，摘得更少。模型常驻内存约 2 GB，冷加载 27 到 85 秒（视磁盘缓存），所以启动时后台预热。

**前台窗口标题不进 state**：试过加「用户前台窗口」字段，typed-decisions 会把 20 句全部判成
0.5 上下，一组不摘、一句不提示，等于没接。零样本下它分不清窗口标题是背景还是问题本身。

语音确认场景另测过 50 句：规则 88%、模型 80%、「规则 + 模型」组合 86% 且误放行 0。
该组合尚未进正式代码，`tools/voice_confirm.py` 仍是纯规则。

## 调用链

```
chat_panel._run_stream（桌宠聊天）/ ChatApiRuntimeHandle._run_with_tools（Agent API、桌宠空间）
  → triage.triage_message(最后一句用户话, history)
      → decision.decide(state, QUESTIONS, scene="triage")   # None = 降级
  → triage.narrow_registry(原工具表, 结果)                   # 收窄
  → 结果.hint_text() 拼到本轮 system 末尾                    # 不污染历史
  → run_tool_loop_with_fallback(收窄表, 带提示 messages)
```

只在工具开关打开时分诊（工具关着就没有可收窄的表）；分诊跑在 worker 线程，不卡 UI。
`app.py` 的 `_start_services` 里调 `decision.preload_in_background()`：开关开着才起线程加载。

问题集写在 `personai/triage.py` 的 `QUESTIONS` 当契约（三个 noul：web / screen / workspace），
阈值 `DROP_BELOW = 0.2`、`HINT_ABOVE = 0.75`，工具分组在 `TOOL_GROUPS`。
加维度就是加一条 question 加一组工具名。

## 文件

- `personai/decision.py`：决策引擎，进程单例、懒加载、可降级、JSONL 日志
- `personai/triage.py`：分诊逻辑
- `personai/runtimes/chat_api.py`：接入点
- `personai/capabilities_page.py`：开关
- 测试：`test_decision.py`（降级场景）、`test_triage.py`（契约与逻辑）、`test_triage_integration.py`（调用链）
- 脚本：`tools/smoke_decision.py`（语音确认 50 句对比）、`tools/smoke_triage.py`（分诊 20 句）、
  `tools/exp_triage.py`（问法 × 检查点对比）

## 下一步

1. 用两周，看 `decisions.jsonl` 里判错了多少：误摘（该给的工具没给）看主模型有没有反问，
   误提示（不需要却提示联网）看有没有乱查。
2. 够几百条再决定要不要微调（Laya 作者提供 Kaggle 双 T4 notebook）。
3. 语音确认路径仍是纯规则；对比实验发现的两个规则漏洞（「不好吧」「我在开会」被判同意）
   是子串匹配问题，用规则修，不上模型。
