## 消息分诊（Message Triage）

**已落地（2026-09-21）**

本地小模型（Laya）在主模型前面做毫秒级判断：每句话要不要联网、看屏幕、翻工作区。分诊结果只影响两件事，对用户完全透明：

1. **收窄工具表**：模型确信用不到某组工具时，本轮不把这组 schema 发给主模型（少 token、少误触）
2. **加提示**：模型确信需要某组工具时，在 system 末尾加一句「本轮判断：需要联网查最新信息」，让主模型直接做，而不是先反问

只做「收窄 + 提示」不做「拦截」，是有意为之：分诊模型不够准，让它有一票否决权会把真需要的工具藏掉；让它只在高置信时发言，错了代价也很小。

### 开关与配置

- `decision.enabled`（默认 `false`）：总开关，关了或加载失败都按原样走
- `decision.model`（默认 `"multilingual"`）：检查点选择
  - `multilingual`：多语言基础款，~100MB，快但零样本一般
  - `typed-decisions`：类型决策专用，~850MB，零样本更准（**推荐**）
  - `english`：英语专用，~850MB，仅当全英文时用
- `decision.device`（默认 `"auto"`）：`cpu` / `cuda` / `auto`
- `decision.log`（默认 `true`）：每次推理写 JSONL 到 `logs/decisions.jsonl`（未来微调数据集）

### 零样本表现（20 句中文，typed-decisions 检查点，CPU）

| 指标 | 值 |
|---|---|
| 该保留的没被摘掉 | 19/20 |
| 误摘（该保留却摘了） | 1 次 |
| 误提示（不需要却提示） | 0 次 |
| 耗时中位 | 148ms |

实测案例：
- ✅「今天天气怎么样」→ 提示联网，摘掉屏幕和工作区
- ✅「我现在在干嘛」→ 保留屏幕，摘掉联网和工作区
- ✅「帮我看看这段代码为什么报错」→ 提示工作区，摘掉联网
- ❌「这个项目的入口在哪」→ 误摘工作区（零样本弱点，微调可修）

### 接入位置

`personai/runtimes/chat_api.py:_run_with_tools()`，在工具轮开始前：
1. 从最后一条用户消息 + 历史 + 前台窗口标题构建 state
2. 调 `triage.triage_message()` 得到分诊结果（或 None）
3. 按结果收窄工具表、生成提示文本
4. 提示注入在本轮 system 末尾（不污染历史）
5. 传收窄后的表和带提示的 messages 给 tool loop

### 文件清单

- `personai/decision.py`：决策引擎骨架（懒加载、降级、日志）
- `personai/triage.py`：分诊逻辑（问题集、阈值、工具组映射）
- `personai/test_decision.py`：决策层单测（7 个降级场景）
- `personai/test_triage.py`：分诊单测（8 个契约与逻辑测试）
- `personai/test_triage_integration.py`：集成测试（验证完整调用链）
- `tools/smoke_triage.py`：冒烟脚本（20 句中文零样本表现）
- `tools/exp_triage.py`：实验脚本（问法 × 检查点对比）

### 下一步

1. **开关加到设置页**：`capabilities_page.py` 已加「消息分诊」开关（默认关），下一轮对话生效
2. **启动预热**：`app.py` 可选在后台线程调 `decision.get_engine().preload()`，避免首次推理冷启动
3. **积攒数据**：决策日志自动写 JSONL，攒几百条真实标注后可微调

### 设计约束

- **可降级**：没装 laya / 没开开关 / 加载失败 / 推理异常，`decide()` 一律返回 None，行为与现在完全一致
- **懒加载**：首次推理才拉权重（多语言 100MB、typed-decisions 850MB），之后常驻；`preload()` 可后台预热
- **线程安全**：多线程环境下只加载一次，推理加锁
- **透明**：用户看不到分诊过程，只感受到「模型不再反问要不要查，直接去查了」
