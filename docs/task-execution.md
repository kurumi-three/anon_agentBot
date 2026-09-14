# Task Execution：从 Discussion 到 Task-Based Sequential

改造完成，现在桌宠空间默认用 **顺序任务执行** 而不是旧的协调器模式。

## 什么变了

**之前（discussion 模式）**：
```
用户："f(x)=x²−3 的极值是多少？"
→ 资料帮手：说 2 句"我找到了极值定义"
→ 协调器："继续"
→ 资料帮手：说 2 句"公式是 f'(x)=0"
→ 协调器："点名执行帮手"
→ 执行帮手：说 2 句"我来算"
→ 协调器："点名通用帮手"
→ 通用帮手：说 2 句"综合一下"
→ 协调器："收敛"
```

**现在（task_execution 模式）**：
```
用户："f(x)=x²−3 的极值是多少？"
→ 资料帮手：完整查教材（可调 search_study 多次，一次性把定义、公式、例题查齐）
→ 通用帮手：完整讲解（看资料帮手的完整输出）
→ 执行帮手：完整验算（把步骤写完）
→ 汇总
```

**核心区别**：
- 帮手不再被 2-4 句约束打断，能完整执行任务
- 没有协调器反复判断"下一个该谁说话"
- 任务按顺序执行，前序任务的完整输出传给下一个任务

## 为什么改

学到 crewAI 的启发：
- **学习场景不是讨论场景**：查教材 + 验算 = 明确任务，不是多视角权衡
- **帮手需要自主性**：资料帮手查一点就停 → 教材没查完整，应该让它一次性查完
- **信息传递要完整**：下一个帮手应该看到前序任务的完整结果，不是截断片段

## 配置

`app-config.json` 新增：

```json
{
  "collaboration": {
    "engine": "task_execution"
  }
}
```

可选值：
- `"task_execution"`（默认）：顺序任务执行
- `"delegation"`：旧的协调器模式（回退用）

## 影响

**不影响**：
- 桌宠空间 UI（任务卡、气泡）
- 数据结构（discussion-members.json）
- 单能力帮手委派（_TaskRunBridge）

**只影响**：
- 多帮手协作的执行流程（从"轮流说话"变成"顺序执行任务"）

## 下一步（未做）

**阶段 2**：任务规划
- 主桌宠判断"这个问题需要哪些任务"
- 简单问题只调 1 个帮手（"1+1 等于多少" → 只要通用帮手）
- 复杂问题调多个（"极值怎么求" → 资料 + 通用 + 执行）

**阶段 3**：帮手自主迭代
- 帮手能自己决定"我要再查一次"
- 未完成 → 继续调工具，max_iter = 10

**阶段 4**：真实讨论场景分离
- 只在"需要多视角权衡"时保留协调器（产品决策、方案对比）
- 学习场景固定走 task_execution

## 测试

```bash
cd /e/personAi_Assistant_py
venv/Scripts/python.exe -m unittest personai.test_task_execution -v
```

全绿。

## 文件

**新增**：
- `personai/task_execution.py` (300 行)
- `personai/test_task_execution.py` (85 行)
- `personai/demo_task_execution.py` (演示脚本)
- `docs/task-execution-refactor.md` (改造记录)

**修改**：
- `personai/workspace_manager.py` (start 方法新增 use_task_execution 参数)

**保留原样**：
- `personai/discussion.py` (旧协调器模式，作为回退)
- `personai/delegation.py` (拆解式委派，作为回退)
