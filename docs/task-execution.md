# Task Execution：多帮手协作的唯一引擎

桌宠空间里 ≥2 个帮手协作时，走 **顺序任务执行**（`personai/agent/execution.py`）。
两套旧引擎都已删除：

- `discussion.py` 协调器轮流发言模式，2026-09-14 删（提交 fb7db26）
- `delegation.py` 拆解式委派模式，2026-09-22 删

`HarnessSpec.strategy` 只剩 `single`（单助手）与 `sequential`（多帮手）。
存量规格或外部调用传 `delegation` 会被静默映射为 `sequential`。
历史会话里 `kind` 为 `discussion` / `delegation` 的记录仍可读、可控、可验收，
这些字符串只是数据标签。

## 定时委托与自主逛站

聊天工具和工作台创建的定时委托都保存在当前实例的 `.personai/scheduled-tasks.json`。用户可以在「定时委托」中查看、暂停或删除，包括按固定时间观看 B 站视频的任务。「日常」页的自主逛站使用单独的生物钟设置。升级前已有的周期委托继续按原计划执行。

## 工具执行后的模型超时

工具成功后，后续模型请求（含正常收尾）达到总等待时限时，工具循环保留已有回执并向当前模型自动续试一次。续试只重发该模型请求，可能产生额外模型用量。再次超时会报告中断；取消会终止续试。

## 什么变了

**之前（discussion 协调器）**：

```
用户："f(x)=x²−3 的极值是多少？"
→ 资料帮手：说 2 句"我找到了极值定义"
→ 协调器："继续" / "点名执行帮手" / "点名通用帮手" / "收敛"
→ 每个帮手每轮只说 2-4 句，历史是截断片段
```

**现在（task_execution）**：

```
用户："f(x)=x²−3 的极值是多少？"
→ 资料帮手：完整查教材（可调 search_study 多次，一次性把定义、公式、例题查齐）
→ 通用帮手：完整讲解（看资料帮手的完整输出）
→ 执行帮手：完整验算（把步骤写完）
→ 汇总
```

核心区别：帮手不再被短轮约束打断；没有协调器反复判断「下一个该谁说话」；
前序任务的完整输出（截到 `_TASK_CONTEXT_CHARS`）传给下一个任务。

## 为什么改（crewAI 的启发）

| | crewAI / task_execution | 旧 discussion |
|---|---|---|
| 编排单位 | 任务（完整） | 对话轮次（2-4 句） |
| Agent 自主性 | 高（迭代、工具、重试） | 低（被动等点名） |
| 协调介入 | 任务边界 | 每一轮 |
| 信息传递 | 完整任务输出 | 截断历史 |

学习场景（查教材 + 验算）是分工执行，不是多视角权衡；帮手查一点就停会导致
教材没查完整；协调器反复判断只增加延迟。

## 入口与控制

- 入口：`task_execution.run_task_execution(objective, participants, events, workspace_id=, harness_spec=)`，
  返回带 `session_id` 的句柄；由 `agent_harness.HarnessController.start()` 统一调用。
- 控制：`pause / resume / retry_agent / reconverge / append_instruction / cancel`，
  在 `_control_checkpoint` 安全点生效（见 `docs/agent-harness-architecture.md`）。
- 事件：`collaboration_events.DiscussionEvents`（名字沿用旧叫法）。
- 会话持久化：`agent/collaboration_sessions.py` 包装事件落 SQLite，`agent/collaboration_control.py`
  提供无头控制。

## 技术细节

- `_task_system_prompt()` 基于 `prompt_protocols.build_worker_prompt()`，assignment 强调
  「完整完成任务，不是只说一两句」。
- `_summarize_tasks()` 基于 `prompt_builder.build_delivery_system_prompt()` 汇总所有任务输出。
- 取消靠 `TaskExecution._cancelled`（threading.Event），每个关键点检查。

## 踩过的坑

1. `build_worker_prompt()` 参数是 `assignment` / `output_contract`；
   `build_delivery_system_prompt()` 需要 `topic` / `delivery_kind`。改前先读真实签名。
2. 测试 mock：`run_member_agent` 是生成器要 `yield`；`resolve_model_config` 返回配置对象；
   `complete_chat` 返回 `{"content": "..."}`。

## 下一步（未做）

- **任务规划**：主桌宠判断「这个问题需要哪些任务」，简单问题只调 1 个帮手。
- **帮手自主迭代**：执行改成循环，检查完成度，未完成继续调工具，`max_iter` 防死循环。
- **真正需要多视角权衡的场景**（方案对比、产品决策）目前没有专门引擎；
  若将来要做，新写而不是复活旧协调器。

## 测试

以下独立测试与验证脚本仅留本地，全新克隆不含这些文件；执行前提见 [开发规范](development-standards.md#6-按影响范围验证)。

```bash
uv run --locked python -m unittest tests.test_task_execution tests.test_multi_agent_runtime -v
```
