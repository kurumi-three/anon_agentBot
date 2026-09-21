# 消息分诊层（Message Triage）

**状态**: 代码已落地，默认关闭，等实测标注

## 实现

本地小模型（Laya）站在主模型前面做毫秒级判断：每句话要不要联网、看屏幕、翻工作区。结果影响两件事，对用户完全透明：

1. **收窄工具表**：模型确信用不到某组工具时，本轮不把这组 schema 发给主模型（省 token、减误触）
2. **加提示**：模型确信需要某组工具时，在 system 末尾注入一句提示，让主模型直接做，而不是先反问

只做「收窄 + 提示」不做「拦截」，有意为之：分诊模型不够准，让它有一票否决权会把真需要的工具藏掉；让它只在高置信时发言，错了代价也很小。

## 文件清单

- `personai/decision.py`: 决策引擎骨架（懒加载、降级、JSONL 日志）
- `personai/triage.py`: 分诊逻辑（问题集、阈值、工具组映射、窗口标题）
- `personai/runtimes/chat_api.py`: 接入点（`_run_with_tools` 内，工具轮前）
- `personai/capabilities_page.py`: 开关 UI（「消息分诊」行，默认关）
- `personai/test_decision.py`: 决策层单测（7 个降级场景）
- `personai/test_triage.py`: 分诊单测（8 个契约与逻辑测试）
- `personai/test_triage_integration.py`: 集成测试（验证完整调用链）
- `tools/smoke_triage.py`: 冒烟脚本（20 句中文零样本）
- `tools/exp_triage.py`: 实验脚本（问法 × 检查点对比）
- `docs/triage.md`: 完整文档（配置、表现、接入位置）

## 配置

`app-config.json` 下 `decision` 节：

```json
{
  "decision": {
    "enabled": false,
    "model": "multilingual",
    "device": "auto",
    "log": true
  }
}
```

- `enabled`: 总开关（默认 `false`）
- `model`: 检查点
  - `multilingual`: ~100MB，快但零样本一般
  - `typed-decisions`: ~850MB，零样本更准（**实验推荐**）
  - `english`: ~850MB，仅全英文时用
- `device`: `cpu` / `cuda` / `auto`
- `log`: 每次推理写 JSONL 到 `logs/decisions.jsonl`（未来微调数据集）

## 零样本表现（20 句中文，typed-decisions 检查点，CPU）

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

## 调用链

```
用户消息
  ↓
ChatApiRuntimeHandle._run_with_tools
  ↓
triage.triage_message(最后一句话, history, 窗口标题)
  ├─ decision.enabled = false? → 返回 None
  ├─ 模型加载失败? → 返回 None
  └─ 推理成功 → Triage(probabilities, drop, hint)
      ↓
narrow_registry(原表, Triage) → 收窄后工具表
      ↓
Triage.hint_text() → 提示文本注入 system 末尾
      ↓
run_tool_loop_with_fallback(收窄表, 带提示 messages)
  ↓
主模型拿到的工具表更窄、system 末尾多了一句提示
```

## 设计约束

1. **可降级**：没装 laya / 没开开关 / 加载失败 / 推理异常，`decide()` 一律返回 None，行为与现在完全一致
2. **懒加载**：首次推理才拉权重（multilingual 100MB、typed-decisions 850MB），之后常驻；`preload()` 可后台预热
3. **线程安全**：多线程环境下只加载一次，推理加锁
4. **透明**：用户看不到分诊过程，只感受到「模型不再反问要不要查，直接去查了」

## 下一步

1. ~~开关加到设置页~~ ✅ 已完成
2. 启动预热：`app.py` 可选在后台线程调 `decision.get_engine().preload()`，避免首次推理冷启动
3. 积攒数据：决策日志自动写 JSONL，攒几百条真实标注后可微调
4. 实测验证：开启开关，正常使用一周，看是否真减少了「要不要查」的反问
