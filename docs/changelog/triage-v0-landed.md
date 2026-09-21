## 消息分诊层 v0 落地清单

**时间**: 2026-09-21  
**状态**: 代码完成，默认关闭，等实测标注

### 已完成

#### 核心实现
- [x] `personai/decision.py`: 决策引擎骨架（懒加载、三种检查点、降级、JSONL 日志）
- [x] `personai/triage.py`: 分诊逻辑（问题集、阈值、工具组映射、窗口标题读取）
- [x] `personai/runtimes/chat_api.py`: 接入点（`_run_with_tools` 内，工具轮前调用）
  - 提取最后一条用户消息 + 历史 + 窗口标题构建 state
  - 调 `triage.triage_message()` 得分诊结果或 None
  - 按结果收窄工具表、生成提示文本
  - 提示注入在本轮 system 末尾（不污染历史）
  - 降级时行为与现在完全一致

#### UI 与配置
- [x] `personai/capabilities_page.py`: 「消息分诊」开关（默认关）
- [x] `app-config.json` 配置项：
  - `decision.enabled`: 总开关（默认 `false`）
  - `decision.model`: 检查点选择（`multilingual` / `typed-decisions` / `english`）
  - `decision.device`: 设备（`auto` / `cpu` / `cuda`）
  - `decision.log`: 是否记录 JSONL 日志（默认 `true`）
- [x] `requirements-decision.txt`: torch + laya 依赖（可选，未装时降级）

#### 测试与验证
- [x] `personai/test_decision.py`: 7 个降级场景单测（全部通过）
- [x] `personai/test_triage.py`: 8 个问题集契约与逻辑单测（全部通过）
- [x] `personai/test_triage_integration.py`: 2 个完整调用链集成测试（全部通过）
- [x] `tools/smoke_triage.py`: 20 句中文冒烟脚本
- [x] `tools/exp_triage.py`: 问法 × 检查点对比实验脚本

#### 文档
- [x] `docs/triage.md`: 完整文档（配置、零样本表现、调用链）
- [x] `docs/features/triage.md`: 特性说明（实现、设计约束、下一步）
- [x] `README.md`: 在功能列表加分诊说明

### 零样本表现（实验数据）

**测试集**: 20 句中文（联网、屏幕、工作区混合）  
**检查点**: `typed-decisions`（~850MB）  
**设备**: CPU

| 指标 | 值 |
|---|---|
| 该保留的没被摘掉 | 19/20 (95%) |
| 误摘（该保留却摘了） | 1 次 |
| 误提示（不需要却提示） | 0 次 |
| 耗时中位 | 148ms |

实测案例：
- ✅「今天天气怎么样」→ 提示联网，摘掉屏幕和工作区
- ✅「我现在在干嘛」→ 保留屏幕，摘掉联网和工作区
- ✅「帮我看看这段代码为什么报错」→ 提示工作区，摘掉联网
- ❌「这个项目的入口在哪」→ 误摘工作区（零样本弱点，微调可修）

### 设计原则

1. **可降级**: 没装 laya / 没开开关 / 加载失败 / 推理异常，行为与现在完全一致
2. **只收窄不拦截**: 分诊模型不够准，只让它在高置信时发言，错了代价也很小
3. **懒加载**: 首次推理才拉权重，之后常驻
4. **线程安全**: 多线程环境下只加载一次
5. **透明**: 用户看不到分诊过程，只感受到「模型不再反问，直接做」

### 下一步

1. **启动预热**: `app.py` 可选在后台线程调 `decision.get_engine().preload()`
2. **积攒数据**: 决策日志自动写 `logs/decisions.jsonl`，攒几百条真实标注后可微调
3. **实测验证**: 开启开关，正常使用一周，看是否真减少了「要不要查」的反问
4. **微调**: 当决策日志积累到 200+ 条真实标注，可微调 typed-decisions 检查点提升准确率

### 文件清单（新增）

```
personai/
  decision.py          (358 行) 决策引擎骨架
  triage.py            (209 行) 分诊逻辑
  test_decision.py     (220 行) 决策层单测
  test_triage.py       (122 行) 分诊单测
  test_triage_integration.py (112 行) 集成测试
  runtimes/
    chat_api.py        (修改) 接入点
  capabilities_page.py (修改) 开关 UI

tools/
  smoke_triage.py      (138 行) 冒烟脚本
  exp_triage.py        (223 行) 实验脚本
  smoke_decision.py    (现有)

docs/
  triage.md            完整文档
  features/
    triage.md          特性说明

requirements-decision.txt  可选依赖
```

### 总计新增代码量

- 核心实现: ~580 行
- 测试: ~450 行
- 工具脚本: ~360 行
- 文档: ~250 行
- **合计**: ~1640 行
