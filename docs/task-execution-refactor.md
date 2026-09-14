# Task Execution 改造记录

## 2026-09-14：阶段 1 完成

**目标**：从 crewAI 启发，改造 discussion 为 task-based sequential execution。

### 问题根因

原 discussion.py (990 行) 的协调器模式：
- 帮手被动等点名，每轮只说 2-4 句（_SPEAK_MAX_TOKENS = 220）
- 协调器要判断 N 次"下一个该谁说话"
- 历史传递是截断片段（每轮 320-520 字），不是完整任务结果

**学习场景不是讨论场景**：
- "f(x)=x²−3 的极值？" = 查教材 + 验算，不是多视角权衡
- 帮手查一点就停 → 教材没查完整
- 协调器反复判断 → 增加延迟

### crewAI 核心区别

| | crewAI | 原 discussion |
|---|---|---|
| 编排单位 | 任务（完整） | 对话轮次（2-4 句） |
| Agent 自主性 | 高（迭代、工具、重试） | 低（被动等点名） |
| 协调介入 | 任务边界 | 每一轮 |
| 信息传递 | 完整任务输出 | 截断历史 |

### 实施：阶段 1（最小改动验证）

**新文件**：
- `personai/task_execution.py` (300 行)：顺序任务执行引擎
  - `run_task_execution()`：入口，返回 TaskExecution 句柄
  - `_execute_task()`：单个帮手完整执行任务（不限轮次，可调工具多次）
  - `_summarize_tasks()`：汇总所有任务结果
  - `_run_sequential()`：后台线程顺序执行

**修改文件**：
- `personai/workspace_manager.py`：
  - `_TaskCollaborationBridge.start()` 新增 `use_task_execution=True` 参数
  - 默认走新引擎，`False` 回退旧 delegation
- `personai/test_task_execution.py` (新增)：基本流程测试
- `personai/demo_task_execution.py` (新增)：真实场景演示脚本

**效果**：
- ✅ 帮手完整执行任务（不受 2-4 句约束）
- ✅ 无协调器循环判断
- ✅ 任务按顺序执行：A 完成 → B 开始 → B 完成 → C 开始
- ✅ 测试全绿

**保留**：
- discussion.py 原封不动，通过参数选择引擎
- 现有 UI、数据结构、事件回调不变

### 下一步（未做）

**阶段 2**：引入任务规划
- 主桌宠判断"这个问题需要哪些任务"
- 简单问题只调 1 个帮手，复杂问题调多个
- 任务输出检查 expected_output，不够就重试

**阶段 3**：帮手自主迭代
- 帮手执行改成 while 循环，检查任务完成度
- 未完成 → 继续调工具 / 生成
- max_iter = 10，防死循环

**阶段 4**：真实讨论场景分离
- 只在"需要多视角权衡"时保留协调器
- 学习场景走 task_execution

### 技术细节

**Prompt 调整**：
- `_task_system_prompt()`：基于 `build_worker_prompt()`，assignment 强调"完整完成任务，不是只说一两句"
- `_summarize_tasks()`：基于 `build_delivery_system_prompt()`，汇总所有任务输出

**上下文传递**：
- 前序任务的完整输出（截断到 _TASK_CONTEXT_CHARS = 1200）传给下一个任务
- 不是截断历史片段

**取消机制**：
- `TaskExecution._cancelled` threading.Event
- 每个关键点检查，立即停止

### 踩坑

1. **函数签名不匹配**：
   - `build_worker_prompt()` 参数是 `assignment` / `output_contract`，不是我假设的 `work_instructions` / `constraints`
   - `build_delivery_system_prompt()` 需要 `topic` / `delivery_kind`，不是 `session_kind` / `objective`
   
   **修法**：读 prompt_protocols/__init__.py 和 prompt_builder.py，用真实签名

2. **测试 mock 不够完整**：
   - `run_member_agent` 是生成器，要 `yield`
   - `resolve_model_config` 要返回字典
   - `complete_chat` 要返回 `{"content": "..."}`

### 验证

```bash
cd /e/personAi_Assistant_py
venv/Scripts/python.exe -m unittest personai.test_task_execution -v
# OK
venv/Scripts/python.exe personai/demo_task_execution.py
# 观察：帮手完整执行，无协调器循环
```

### 文件清单

**新增**：
- personai/task_execution.py (300 行)
- personai/test_task_execution.py (85 行)
- personai/demo_task_execution.py (70 行)

**修改**：
- personai/workspace_manager.py (+3 行导入, +14 行参数)

**未改动**：
- personai/discussion.py (保留原样)
- personai/delegation.py (保留原样)
- UI 层 (chat_panel, workspace_canvas)

---

## 设计笔记

**为什么不删 discussion.py？**

虽然学习场景不需要讨论，但：
1. 代码库可能有其他真正需要讨论的场景（产品决策、方案对比）
2. 阶段 1 只验证"帮手能完整执行"，任务规划还没做
3. 保留旧引擎作为回退，降低风险

**什么时候真的需要讨论？**
- "这个方案可行吗？"（技术 / 成本 / 时间多维度权衡）
- "这两个教材哪个更好？"（对比评估）

**学习场景的特征**：
- 明确任务：查教材 → 验算 → 生成答案
- 不是多视角权衡，是分工执行

**下一步重点**：
- 任务规划器：主桌宠判断"需要哪些任务"
- 简单问题不要调 3 个帮手（浪费 token）
