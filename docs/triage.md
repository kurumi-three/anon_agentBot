# 工具选择与保留的本地模型接口

更新：2026-09-28。

桌宠聊天和 Harness 使用同一个工具循环。内置工具与已启用插件通过 ToolRegistry 提供用途、参数和处理器，当前聊天模型负责选择工具、回答或追问。

本地 Laya 模型暂时仅保留接口：`personai.providers.decision.decide(state, questions)` 支持 choice、score、noul；模型、依赖、已有权重及 `decision.model` / `decision.device` 配置继续保留。没有设置开关（[0020](decisions/0020-fewer-switches.md) 去掉了 `decision.enabled` 与“本地模型”设置页）；没有调用方就不会加载，环境变量 `PERSONAI_DECISION_ENABLED=0` 仍可强制关闭。已有本地验证脚本时可用 `tools/smoke_decision.py` 手动验证模型（脚本不随 Git 仓库发布）。应用启动、聊天和任务均不自动调用或预热它，旧 `decision.preload` 配置不会触发启动加载。

旧自动能力建议层和对应提示词注入已移除。主模型仍获得完整的已启用工具表，插件仍执行原有确认、超时、取消与证据记录。

工具循环检查参数 schema 的顶层 required 键。缺少参数时不会调用处理器或申请批准，会返回 needs_input 和缺失字段；参数补齐后仍须经过原有确认。该检查不替代处理器的字段类型与业务校验。执行中收到新要求时，主模型重新判断，旧的工具计划不会直接执行。
