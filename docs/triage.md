# 消息分诊（Message Triage）与本地决策层

**状态**（2026-09-22）：代码已落地并提交，默认关闭；只接在 Agent API / 桌宠空间的
`chat_api` 运行时上，桌宠自己的聊天面板 `chat_panel` 尚未接入。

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
| `enabled` | `false` | 总开关；关着、没装依赖、加载失败、推理异常，行为与不分诊完全一致 |
| `model` | `multilingual` | 检查点：`multilingual`（644MB，快）/ `typed-decisions`（843MB，零样本更准）/ `english` |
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
「今天天气怎么样」→ 提示联网、摘掉屏幕和工作区；「我现在在干嘛」→ 保留屏幕；
「帮我看看这段代码为什么报错」→ 提示工作区；「这个项目的入口在哪」→ 误摘工作区（零样本弱点）。

语音确认场景另测过 50 句：规则 88%、模型 80%、「规则 + 模型」组合 86% 且误放行 0。
该组合尚未进正式代码，`tools/voice_confirm.py` 仍是纯规则。

## 调用链

```
ChatApiRuntimeHandle._run_with_tools
  → triage.triage_message(最后一句用户话, history, 前台窗口标题)
      → decision.decide(state, QUESTIONS, scene="triage")   # None = 降级
  → triage.narrow_registry(原工具表, 结果)                   # 收窄
  → 结果.hint_text() 拼到本轮 system 末尾                    # 不污染历史
  → run_tool_loop_with_fallback(收窄表, 带提示 messages)
```

问题集写在 `personai/triage.py` 的 `QUESTIONS` 当契约（三个 noul：web / screen / workspace），
阈值 `DROP_BELOW = 0.25`、`HINT_ABOVE = 0.75`，工具分组在 `TOOL_GROUPS`。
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

1. 接进 `chat_panel._run_stream`，桌宠日常聊天才真正用上。
2. 开关文案与默认检查点对齐实验结论（默认改 typed-decisions 或在文案里说明体积）。
3. 启动时后台 `decision.preload_in_background()`。
4. 开一周攒 `decisions.jsonl`，够几百条再决定要不要微调（Laya 作者提供 Kaggle 双 T4 notebook）。
