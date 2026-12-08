# 命令型 MCP 插件（command-stdio）

从 2026-11 起插件支持两种运行时。此前只支持 `python-stdio`（包内 Python 脚本），
现在可以用任意本地命令启动 MCP 服务——主要面向 `npx`/`uvx` 生态里现成的
MCP server。

## plugin.json 差异

```json
{
  "schemaVersion": 1,
  "id": "mcp-filesystem",
  "name": "文件系统 MCP",
  "version": "1.0.0",
  "description": "@modelcontextprotocol/server-filesystem 的包装。",
  "runtime": {
    "kind": "command-stdio",
    "command": "npx",
    "args": ["-y", "@modelcontextprotocol/server-filesystem", "."],
    "env": {}
  },
  "permissions": ["读写指定目录的文件"]
}
```

- `command`：纯可执行文件名（走 PATH），不允许路径分隔符——插件包不能自带
  或指向任意本地程序。
- `args`：至多 32 项、单项 4000 字符。
- `env`：至多 8 项固定环境变量，只覆盖自己声明的键。
- 包内通常只有 `plugin.json`（命令不来自包内）；附属文件仍可放，但 MCP
  进程的工作目录是插件数据目录，不是包目录。

## 与 python-stdio 的行为差异

| 维度 | python-stdio | command-stdio |
| --- | --- | --- |
| 启动 | 用户选定的解释器跑包内脚本 | PATH 解析 command + args |
| 环境变量 | 白名单（不含 PATH/API key） | 白名单 + PATH + 用户目录等 + 清单 env |
| 首次运行 | 不联网 | 可能联网下载依赖（`-y` 的 npx/uvx） |
| 启用对话框 | 填 Python 解释器路径 | 展示完整命令行，确认信任 |

command 型子进程继承 `PATH`、`USERPROFILE`、`APPDATA` 等（npx 需要），
仍不继承 `PERSONAI_DATA_DIR`、API key 或完整宿主环境。

## 安全边界

后台管理中的显式启用和工具发现会运行进程；受管 Agent 会话的实际工具调用由统一执行后端检查。当前应用层后端无法隔离任意命令型进程，因此会在启动前拒绝受管调用，不能靠插件清单或人工确认绕过。后续需要有文件、网络和子进程隔离的后端才会开放，详见 [架构对照与演进](architecture-reference.md)。


- 显式信任：启用必须用户确认，展示完整命令行
- 包内容 digest 防篡改：改包内任何文件（含清单）后调用一律拒绝
- 每次发现/调用都是一次性进程：不常驻，退出由 Job Object 保证
- 所有工具调用都要宿主确认（`requires_confirmation` + `strong_confirmation`）
- 结果只接受 MCP 文本内容，上限 32000 字符

## 独立技能（SKILL.md）与知识边界

`.personai/skills/<skill-id>/SKILL.md` 是 PersonAI 统一的标准技能格式（兼容 Claude Code / Codex / DeepSeek Harness）。frontmatter 的 `name`/`description` 决定何时在动态提示词中登记一行索引（支持中英文词项与二字匹配），正文及附属 `references/`、`scripts/` 由模型通过 `read_file` 按需读取——大量技能不撑爆每轮提示词。

```markdown
---
name: pdf-tools
description: 提取 PDF 文本和表格。读取、转换或检查 PDF 时使用。
---

# PDF 工具
读取 references/formats.md 后再转换文档。
```

**两种入库来源完全统一**：
- **管理后台「设置 → 扩展 → 技能 (Skills)」**：支持新建、编辑、启停、删除，以及从本地目录或 ZIP 导入第三方 `SKILL.md` 技能包。
- **对话内 `learn_skill` 自学工具**：用户让助手「学会这套方法/流程」时，经 fail-closed 安全审查 + 用户确认后，直接生成标准 `.personai/skills/<skill-id>/SKILL.md`，立即可在后台管理并按需召回（不再与 `knowledge/learned/` 混放）。

### 记忆、技能、知识库与教材库的分工边界

| 概念 | 回答什么问题 | 存储位置 | 注入 / 使用方式 |
| --- | --- | --- | --- |
| **长期记忆 (`MEMORY.md`)** | 关于「你」的稳定偏好、称呼、习惯 | `.personai/memory/MEMORY.md` | 放提示词稳定前缀（最大化 Prompt Cache）；历史对话另存 `episodes.db` 按需召回 |
| **标准技能 (`Skills`)** | **「怎么做」**——可复用的步骤、SOP、方法论 | `.personai/skills/<id>/SKILL.md` | 仅注入一行索引，模型按需 `read_file` 读取正文；`write_file`/`edit_file` 禁止绕过审查直接篡改 |
| **本地知识库 (`knowledge/`)** | **「是什么」**——用户本地项目笔记、约定，以及 `github_study` 每日精读开源项目笔记（`knowledge/learned/`，同时兼容历史笔记） | `<项目根>/knowledge/**/*.md` | `knowledge_loader` 按关键词摘录背景片段，或模型调用 `search_knowledge` 检索，仅作背景参考 |
| **教材学习库（可选 `study` 插件）** | 系统化教材、PDF 课件与复习进度 | `<项目根>/study/<合集>/<科目>/` | 安装官方 `builtin.study` 插件后启用 `import_study_material` / `search_study_notes` 等工具 |
