# 项目内的学习 Skill 工作流

> 历史文档。这里记录的是已移除的内置学习工具。当前可在 [后台的知识包入口](admin-web.md) 启停学习知识包。

教学行为由 `personai/skills/learning-system/SKILL.md` 和同目录 `references/` 管理。
这是 PersonAI 桌宠使用的项目资源；读写操作仍由 `personai/learning/` 工具与数据库执行。

| 文件 | 负责内容 |
| --- | --- |
| `SKILL.md` | 学习入口、任务选择、用户节奏与总体原则 |
| `references/planning.md` | 何时建课、确定目标与组织知识点 |
| `references/teaching.md` | 讲解方式、答疑、续学与练习选择 |
| `references/assessment.md` | 出题、等待作答、按要点评估与反馈 |
| `references/review.md` | 解释错因、变式练习、记录与结束复习 |
| `workflow.json` | 触发词、按状态选择章节、资源路径 |

同一条既有运行链加载技能：

```text
桌面 / QQ / 任务 → Harness / ChatApiRuntime
  → learning.context 取得当前会话范围内的记录
  → learning.workflow 读取 SKILL.md + 一份相关说明
  → 模型按 Skill 教学，调用学习工具
  → 原有确认、版本校验、SQLite 事务及来源记录
```

`context.py` 负责会话隔离与数据摘要；`workflow.py` 只解析本地清单、选择文件和加载正文。
教学步骤不再写在 `context_for_turn` 的字符串中，工具描述保留参数、状态与版本等调用契约。
前两阶段的数据库、评估、管理页和工具授权保留；不改变 HarnessSpec、AgentHost 或会话结构。

运行时自动加载入口和一份相关说明。建课请求即使没有已有科目也会加载；
存在本会话待处理评估时，普通答案可以接回评估。普通闲聊、无学习状态的“继续修复接口”不加载。
触发采用本地词匹配与状态，不额外调用模型。它不是完美的语义分类器：实际意图改变时，
模型可用 `read_learning_workflow(section=...)` 读取合适章节。参数 `overview` 对应入口。

每个相关轮次重新读取文件，修改 Markdown 或路由后下一次读取即生效，无需重新编译 Python。
载荷有大小限制；未知章节、越界路径、缺失资源通过工具返回明确错误。
清单或资源缺失时会记录加载失败，不声称 Skill 已执行。Skill 的文字不授予额外权限，
不替代隔离、确认、真实作答来源或版本冲突检查。

现有 Pack 继续按原规则提供资料与技能片段；这套流程有自己的入口与分阶段加载，
不会因 Pack 的片段长度限制而丢失后半段规则。工作流资源列入 wheel 和 PyInstaller 的数据清单。

修改教学规则优先改 Markdown；新增工具、数据库约束或执行能力时再改 Python。
不要仅修改示例来绕过数据校验，也不要把提示词当作系统沙箱。
