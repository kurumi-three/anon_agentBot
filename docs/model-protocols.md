# 模型协议

在管理页「模型配置 → 添加模型服务 / 编辑」中选择服务商支持的协议。
模型名称与协议分别保存；模型名称本身不能决定接口格式。

| 设置 | 请求端点（服务地址之后） | 鉴权 |
| --- | --- | --- |
| OpenAI 兼容（Chat Completions） | `/chat/completions` | Bearer API Key |
| OpenAI Responses | `/responses` | Bearer API Key |
| Anthropic（Messages） | `/messages` | `x-api-key`、`anthropic-version: 2023-06-01` |

服务地址填写 API 基础地址，例如 `https://api.openai.com/v1` 或
`https://api.anthropic.com/v1`，不要填写完整补全端点。与原设置一致，
省略 `/v1` 时保存和测试会自动补齐。代理服务应按其文档填写基础地址。

读取模型列表、连接测试使用表单当前协议，测试不会保存配置。
模型列表仍读取 `/models`，使用相应协议的鉴权头；服务商不提供列表时可手动填写模型名称。
保存后，后续聊天、工具决策与工具结果收尾均使用该模型服务的协议。
旧配置没有 `protocol` 字段时按 `openai` 处理，不根据模型名称猜测或自动重试其他协议。
API 支持值为 `openai`、`openai-responses`、`anthropic`；环境变量兜底可使用 `AI_PROTOCOL`。

三种协议共用现有取消、超时、连接阶段重试和用量统计机制。新协议支持文本、图片、
非流式函数调用及文本流式回复。Responses 请求使用 `store: false`，工具回合携带原始
函数调用和加密推理项；Messages 工具回合保留原内容块与签名，合并同轮工具结果。
新协议使用服务端默认采样参数；Chat Completions 保留旧配置的温度行为。
本接入不暴露服务商自带的搜索、代码执行等托管工具。

主程序通过共享 `ModelService` 发起请求，三种协议由 `builtin.model-providers` 内置插件注册。保存的模型配置保持原格式；协议注册与普通配置读取都不发起网络请求。默认模型切换从下一次请求生效，正在运行的请求与重试使用开始时的配置副本。插件停用会取消请求并阻止后续请求，详见 [内置服务插件](service-plugins.md#调用模型与管理协议)。

协议匹配并不保证账户或模型支持工具调用。HTTP 401 仍需检查地址、密钥和服务权限。

参考：[OpenAI Docs — Function calling](https://developers.openai.com/api/docs/guides/function-calling)、
[Anthropic Messages](https://platform.claude.com/docs/en/api/messages)。
