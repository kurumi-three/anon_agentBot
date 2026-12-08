# PersonAI 第三方插件清单与运行规范

## 最小包结构
```text
my-plugin/
├── plugin.json    # 必填：schemaVersion=1 清单
├── server.py      # python-stdio 入口（只用标准库最佳）
└── SKILL.md       # 可选：≤32KB UTF-8，启用插件时自动注入给 Agent
```

## `plugin.json` 字段规范
- 必填：`schemaVersion`（固定 `1`）、`id`（`[a-z][a-z0-9-]{0,23}`）、`name`、`version`、`description`、`runtime`、`permissions`（至多 8 项中文说明）。
- 可选：`configSchema`（至多 12 项）、`skills`（`{"keywords": [...], "files": ["SKILL.md"]}`，至多 4 份 `.md`）。
- `runtime` 三种类型：
  - `{"kind": "python-stdio", "entry": "server.py", "keepAlive": true}`
  - `{"kind": "command-stdio", "command": "npx", "args": [...], "env": {}, "keepAlive": true}`
  - `{"kind": "http", "url": "https://...", "transport": "streamable-http", "headers": {"Authorization": "Bearer ${token}"}}`

## `configSchema` 与安全边界
- 支持类型：`string`、`secret`、`boolean`、`number`、`select`（需提供 `choices`）。
- `secret` 字段禁止写非空 `default`，保存后由宿主加密存储，绝不回传明文。
- stdio 插件可绑定 `env`（禁止覆盖 `PATH`、`PYTHON*`、`PERSONAI_*`、`DYLD_*` 等系统保留变量）。
- http 插件可绑定 `header` 或在 `runtime.headers` 使用 `${key}` 占位符（仅限 `configSchema` 声明的键）。
- 数据目录通过环境变量 `PERSONAI_PLUGIN_DATA_DIR` 读取，日志只能写 `sys.stderr`，**禁止向 `sys.stdout` 输出非 JSON-RPC 内容**。
