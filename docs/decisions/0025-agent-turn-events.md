# 0025：SQLite 中的 Agent 执行事件日志

状态：已实现。适用于 Python Agent Host 管理的轮次。

## 问题

现有 turn 行只记录当前状态，工具证据保存每个执行的最终状态。应用重启后，按 turn 查不到模型步骤、工具调用和结束之间的顺序。后续诊断和 Hook 需要这组事实。

## 决定

在现有 `agent-sessions.db` 增加 `agent_turn_events`。为新 turn 追加以下事件，用 `sequence` 排序，用 `turn_id` 定位同一轮。

| 事件 | 记录时机 |
| --- | --- |
| `turn/start` | 创建 turn，与 turn 行同事务提交 |
| `step/start` | Chat API 发起一次模型步骤；供应商故障换线仍算同一步 |
| `tool_call` | 工具执行证据首次写入；记录工具名、调用 ID 和步骤（适配器未报步骤时为空） |
| `tool_result` | 工具进入终态；用同一执行 ID 关联，区分完成、未执行和执行效果未知 |
| `turn/end` | turn 首次结算；记录状态和原因码，同事务提交 |
| `context/compacted` | [0027](0027-context-compaction.md) 写入上下文检查点时追加；只记裁剪边界与估算量，摘要正文单独存放 |

日志记时间、状态和关联 ID。参数和结果摘要由既有的脱敏工具证据保存，可按 `execution_id` 查阅。日志不存提示词、原始工具内容和异常正文，不用它重放工具。启动恢复先结算遗留工具，再以 `runtime_lost` 结束被中断的本地 turn。首个结算状态同时写入 turn 行和 `turn/end`；重复结算不覆盖状态。结束后仍可补记交付凭证，凭证只进入工具证据表。删除 turn 时由外键清理对应日志。旧 turn 保留原记录，不补造过去的事件；会话列表和消息继续从现有表读取。未收到最终答复、启动失败和进程丢失分别有专门的原因码；其他结局使用状态码，详细错误仍在该轮原有错误消息里。

本次采用 [DSH 调研](../harness-agent-loop.md#_3-4-顺序铁律)中「先持久化、后通知」的顺序。会话树、消息存储与 Rust harness 沿用各自契约；执行日志首版只解释已经发生的事。

## 阶段耗时与只读工具调度

Chat API 以 `phase/start` 和 `phase/end` 记录上下文准备、每次模型请求尝试、工具批次、审批和用户提问。`span_id` 关联同一阶段的起止，`output/first` 记录从轮次运行到首段可见答复的时间。工具批次可能包含审批或提问，统计总耗时时应避免重复相加。`tool_result` 记录每项调用的实际结果。轮次取消或进程退出时，未结束的阶段可结合 `turn/end` 判断中断。

桌宠、工作台和默认任务按兼容的连续调用组批。本地只读工具每批最多 4 项，联网每批最多 2 项。首批工具包括 `read_file`、`list_files`、`web_search` 和 `web_fetch`。每次派发都复核权限，审批、Hook、写入和进程工具顺序执行。每批等待已派发的工具收尾，按模型调用顺序回填结果，再决定是否执行下一批。QQ 群聊使用最多两项并发搜索。组批方式参考了 [DeepSeek Harness 的工具执行器](https://github.com/deepseek-ai/deepseek-harness/blob/4b399c39/packages/core/tools/src/batch.ts)。

本机 Agent API 使用现有 Bearer 鉴权。通过 `GET /api/v1/sessions/{session_id}/turns/{turn_id}/trace` 查询，`limit` 取值 1 到 200，`after` 使用上一页的 `nextSequence`，`hasMore` 表示还有事件。日志可跨进程读取，阶段数据只记录名称、序号、耗时、状态和计数。

## 查询与验收

从已配置数据目录读取一轮的前 100 条事件：

```python
from personai.agent import sessions

turn = sessions.latest_turn("agent-session-example")
if turn:
    events = sessions.list_turn_events(turn["id"])
    for event in events:
        print(event["sequence"], event["event_type"], event["step"], event["data"])
```

再调用 `list_turn_events(turn_id, after=最后一条的序号)` 可读下一页。以隔离数据实际跑一轮带工具的 Chat API 任务，退出并从独立进程查询。验证步骤编号、工具结算和 turn 结尾；另验证运行中退出、重复结算和旧数据库升级。

隔离验收：使用模拟供应商走实际 Agent Host 和 Chat API 工具循环，写入进程退出后由另一个 Python 进程读取。验证了正常完成、取消时运行中工具效果未知、旧数据库迁移、启动恢复、按序翻页和删除会话后的清理。13 个相关 Python 模块共 196 例无失败，仓库静态检查与文档构建通过。
