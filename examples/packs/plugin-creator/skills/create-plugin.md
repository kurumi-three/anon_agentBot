# 为 PersonAI 编写并自测一个本地插件

当用户要求“帮我写一个插件”时，按以下步骤在当前工作区交付，不要修改 PersonAI 宿主核心代码：

## 1. 设计工具与注解
- 每个插件最多 8 个工具；工具名匹配 `[a-zA-Z0-9_.-]{1,64}`。
- 准确声明 MCP `annotations`：纯查询工具标 `{"readOnlyHint": true, "destructiveHint": false}`，方便用户在后台设为「只读自动允许」。
- 如需 API Key 或开关，声明 `configSchema`，不要把密钥写死在代码里。

## 2. 生成最小 Python MCP 服务（`server.py`）
- 逐行读取 `sys.stdin` JSON-RPC 2.0，写出单行 JSON 到 `sys.stdout` 并 `flush()`：
  - `initialize` → 返回 `{"protocolVersion": "2025-03-26", "capabilities": {"tools": {}}, "serverInfo": {"name": "...", "version": "1.0.0"}}`
  - `notifications/initialized` → 忽略无响应
  - `tools/list` → 返回 `{"tools": [{"name", "description", "inputSchema", "annotations"}]}`
  - `tools/call` → 执行后返回 `{"content": [{"type": "text", "text": "..."}]}`，异常时返回 `{"isError": true, "content": [{"type": "text", "text": "错误说明"}]}`
- 同步生成 `SKILL.md`，用简明中文说明何时调用各工具及输入约定。

## 3. 交付前必须做离线冒烟测试
用隔离参数启动 `python -I -B -u -X utf8 server.py`，依次向 stdin 写入 `initialize`、`notifications/initialized`、`tools/list`、`tools/call` 四条 JSON-RPC 消息，确认返回合法 JSON 且无额外 stdout 杂音。

## 4. 引导用户一键装载
测试通过后，把插件文件夹的绝对路径告诉用户，并提示：
1. 打开「Web 管理后台 → 插件与扩展 → 插件市场 → 本地安装」；
2. 勾选 **「开发模式链接」**，填入该目录路径后点击链接；
3. 切到「已安装」填写配置（如有）并启用；后续修改代码只需点卡片上的 **「重载」** 即可生效。
