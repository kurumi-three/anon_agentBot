<div align="center">

# PersonAI Assistant

**本地优先的桌面 AI 助手与 Agent 桌宠平台**

模块化单体核心 · Live2D 桌面伴侣与本地语音 · 可核验的工具审批与沙箱 · 官方插件、MCP 与标准技能

简体中文 | [English](README_EN.md)

[![Version](https://img.shields.io/badge/version-0.3.0-2563eb.svg)](CHANGELOG.md)
[![Python](https://img.shields.io/badge/python-3.10--3.14-3776ab.svg)](pyproject.toml)
[![Frontend](https://img.shields.io/badge/UI-React%2018%20%C2%B7%20PySide6%20%2F%20Electron-0ea5e9.svg)](ui/package.json)
[![License: MIT](https://img.shields.io/badge/License-MIT-22c55e.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/platform-Windows%20First-0078d4.svg)](#方式一windows-便携版推荐用户使用)

[**⬇️ 下载 Windows 便携版**](../../releases/latest) · [快速开始](#快速开始) · [核心能力](#核心能力) · [架构总览](#架构总览) · [开发文档](docs/index.md) · [安全说明](SECURITY.md) · [更新日志](CHANGELOG.md)

</div>

<!-- 界面预览位：将实际运行截图或 GIF 放入 docs/public/ 后取消下方注释即可在首页展示
<p align="center">
  <img src="docs/public/preview-workbench.png" alt="桌宠空间工作台与工具审批" width="88%" />
</p>
<p align="center">
  <img src="docs/public/preview-pet.gif" alt="Live2D 桌面伴侣与语音交互" width="43%" />
  <img src="docs/public/preview-admin.png" alt="应用内全窗口设置与插件卡片" width="43%" />
</p>
-->

---

PersonAI Assistant 是一个以桌宠形态常驻桌面的**本地优先（Local-First）AI 助手**，采用 **Python 模块化单体后端 + React 18 / TypeScript 多入口前端**，同时支持 **PySide6 原生桌面端**、**Electron 轻量薄壳（WebGL Live2D）** 以及 **Linux 无头 Docker 部署**，Windows 优先且保持跨平台可移植性。

它的设计核心是 **「通用底座 + 受控扩展」**：核心只负责模型路由、上下文感知、长期记忆、工具能力与安全审批；QQ 渠道、游戏陪玩、B 站深度互动与教材学习库以官方插件包按需挂载，第三方工具通过 MCP 接入，可复用工作流通过标准 `SKILL.md` 沉淀，不硬编码进核心。

## 界面形态

| 场景入口 | 界面形态 | 说明 |
| --- | --- | --- |
| **桌面常驻桌宠** | PySide6（OpenGL Live2D） / Electron 薄壳（同源 WebGL `/pet/`） | 透明置顶、像素级鼠标穿透与跨屏缩放记忆、Galgame 名牌快捷对话底栏、目光跟随 / 物理倾角 / 抚摸与拖放文件交互、单开手风琴右键卡片、本地语音唤醒与口型同步 |
| **桌宠空间工作台** | 扁平实色 React 18 工作台（`/app/`） | 左侧「工作台 / 观察日常 / 定时委托 / 全部记录」与分空间会话树、48px 面包屑顶栏、居中纯净对话流、底部一体化输入卡（模型切换 / 上下文窗口环形指示 / `@文件` 引用 / `/compact` 压缩）、审阅卡片与可折叠工具过程 |
| **全窗口设置 & 插件中心** | 应用内全窗口视图 + 独立 Web 后台（`/admin/`） | 点击设置即全窗口切换（左上角 `← 返回工作台`，不遮挡工作区），默认仅监听 `127.0.0.1`；插件支持原地展开的 `PluginCard` 配置（长说明折叠、吸底保存栏、悬浮保存提示与一键卸载）以及 `插件配置 / 插件列表` 双视图 |

## 核心能力

- **统一桌宠身份、细腻互动与语音交互**
  - 始终只有一个持续存在的主桌宠与一套分层人设（`roles/`：`system / identity / soul / style`）；思考、执行、等待确认与交付均为任务状态，而非人格切换。
  - **双宿主 Live2D 渲染**：既支持 PySide6 内置 OpenGL Live2D，也提供 [Electron 薄壳](desktop-electron/README.md) 通过同源 WebGL `/pet/` 直接加载模型库（零 `mousemove` 同步 GPU 回读的离屏透明度遮罩像素穿透、跨 100%/150% DPI 屏幕记忆位置与缩放）。
  - **自然桌宠细节**：支持双击切换半身/全身、全局目光跟随、物理倾斜、抚摸与长按捏脸互动、拖放文件直发工作台、自适应气泡淡出、全屏应用免打扰，以及单开手风琴右键菜单卡片。
  - **本地语音闭环**：语音输入默认使用本地 `sherpa-onnx` 中文模型（支持可选唤醒词与停顿自动发送，也可切换 OpenAI 兼容转写接口）；语音输出支持 **Edge TTS**（零配置）与本地 **GPT-SoVITS**，播放音量实时驱动嘴部口型。
- **面向真实任务的 Agent 运行时**
  - **Provider 无关与有序回退**：接入任意 OpenAI 兼容 `/v1` 接口，支持默认模型故障时按有序备用名单自动切换（[ADR 0018](docs/decisions/0018-model-fallback.md)）及只读子代理审阅路由（`review_model`）。
  - **上下文与缓存优化**：稳定系统提示词与动态上下文分离以最大化前缀缓存命中率（[用量与缓存](docs/usage-and-cache.md)）；支持自动上下文压缩检查点（[ADR 0027](docs/decisions/0027-context-compaction.md)）、工具上下文预算与定义延迟加载（[ADR 0015](docs/decisions/0015-deferred-tool-definitions.md)、[ADR 0028](docs/decisions/0028-tool-context-budget.md)）与原会话断点续跑。
  - **人机协同与定时委托**：支持执行中主动提问（`ask_user`，[ADR 0023](docs/decisions/0023-ask-user.md)）、结构化审阅卡片、工作区斜杠命令（`/help`、`/status`、`/compact` 及自定义模板）、定时委托（Automations）、观察日常与 SQLite 执行事件日志。
- **默认安全与边界隔离**
  - 所有工具与插件经统一能力适配器（`personai/platform_adapter/`）访问系统，由 `PolicyEngine` 执行 `ALLOW / ASK / DENY` 决策。
  - 支持 Windows **AppContainer + Job Object** 沙箱执行工作区命令与受限 MCP 插件（[ADR 0008](docs/decisions/0008-windows-sandboxed-plugin-execution.md)、[ADR 0021](docs/decisions/0021-sandboxed-workspace-shell.md)）；POSIX 环境采用进程组隔离与 `tini` 信号清理。
  - 内置提示注入防护（`<untrusted>` 隔离块与命中升格审批，见 [提示注入防护](docs/prompt-injection-defense.md)）；云端 API Key 使用 Windows DPAPI 加密存储。
- **上下文感知、长期记忆、技能与知识边界**
  - 代码监听（`watchdog`）、可选屏幕感知（定时截图 + vision 模型 / 本地 OCR），配合全屏免打扰与截图排除应用规则。
  - 长期记忆、标准技能、本地参考资料与可选教材学习库各自职责单一、目录分离，避免概念重叠：

| 层级 | 放什么（职责） | 保存位置 | 触发与管理方式 |
| --- | --- | --- | --- |
| **长期记忆** | 关于「你」的稳定偏好、称呼、作息与历史对话 | `.personai/memory/MEMORY.md`、`episodes.db` | 稳定前缀常驻注入 + FTS5/向量对话召回；设置「长期记忆」与 `save_memory` / `recall_memory` |
| **标准技能 (Skills)** | **「怎么做」**——可复用的方法论、工作流、SOP（兼容 Claude Code / Codex / DSH） | `.personai/skills/<id>/SKILL.md` | 按中英文词项相关度仅注入一行轻量索引，模型按需 `read_file` 懒加载；设置「技能 (Skills)」与对话 `learn_skill` 自学统一归口 |
| **本地知识库** | **「是什么」**——你的项目笔记、背景约定与每日 GitHub 开源项目精读笔记 | `knowledge/**/*.md`（含 `knowledge/learned/`） | 按标题与关键词打分直接摘录背景参考（`knowledge_loader` / `search_knowledge`），不作为操作步骤指令 |
| **教材学习库（可选插件）** | 结构化教材、PDF 课件与学习进度 | `study/<合集>/<科目>/` | 安装官方 `study` 插件后启用 BM25 检索与 PDF 导入 |

- **分层扩展体系**
  - **官方插件包**（`plugins/qq/`、`plugins/gal/`、`plugins/bilibili/`、`plugins/study/`）：随版本附带摘要目录核对后按需安装（[ADR 0014](docs/decisions/0014-official-plugin-packages.md)），并可声明后台管理页面与卡片内联面板（[ADR 0017](docs/decisions/0017-plugin-admin-pages.md)）。
  - **第三方 MCP 工具插件**：支持 `mcpServers` JSON、本地文件夹/ZIP 安装可信 `python-stdio` / `command-stdio` / 远程 HTTP(SSE) MCP 服务，默认由宿主统一执行显式授权（[插件使用与开发](docs/plugins.md)）。
  - **标准技能（`SKILL.md`）**：放在 `.personai/skills/`，支持后台新建/导入（ZIP/文件夹）及对话 `learn_skill` 安全审查后自动沉淀，按需读取不撑提示词。

---

## 快速开始

### 方式一：Windows 便携版（推荐用户使用）

前往 [GitHub Releases](../../releases/latest) 下载最新的 `PersonAI-*-windows-portable.zip`（如尚未发布，可按下方「[Windows 便携版](#windows-便携版)」自行构建）：

1. 解压到任意可写目录（目录内自带 `portable.flag`，数据默认保存在同级 `.personai/`，卸载只需删除该目录）。
2. 双击 `PersonAI.exe` 启动；首次启动会引导进入设置页，内置 **DeepSeek / SiliconFlow / Kimi / 通义千问 / 智谱 GLM / OpenRouter / OpenAI / Anthropic / Ollama** 一键预设，填入 API Key（或直接启用本地 Ollama）并测试连通后即可开始对话。
3. 在工作台支持拖拽图片与文件、输入 `@` 引用工作区文件、实时查看上下文窗口环形占用与一键 `/compact` 压缩，并可在设置页手动检查 GitHub Releases 新版本。

> **关于 Windows SmartScreen 与校验**：
> - 本项目为个人开源软件，尚未购买商业 EV 代码签名证书。首次运行 `PersonAI.exe` 时若出现 Windows SmartScreen 拦截，可先对照 Release 附带的 `SHA256SUMS.txt` 校验压缩包哈希（PowerShell：`Get-FileHash PersonAI-*-windows-portable.zip -Algorithm SHA256`），核对一致后点击「更多信息 → 仍要运行」。

### 方式二：Linux / 服务器无头部署（Docker Compose）

适合在 2 核 2G 云服务器上 24 小时运行 Web 工作台、管理后台与 QQ 插件（日常内存约 100~160 MB）：

```bash
git clone https://github.com/kurumi-three/anon_agentBot.git && cd anon_agentBot
docker compose up -d --build
# 默认仅监听服务器 127.0.0.1:8765，推荐通过 SSH 隧道在本地浏览器访问：
# ssh -L 8765:127.0.0.1:8765 <user>@<server-ip>
```

访问令牌位于 `./data/.personai/agent-api-token`，更多部署选项见 [`docker-compose.yml`](docker-compose.yml)。

### 方式三：从源码运行（PySide6 桌面端 / 无头 Web）

项目使用 [uv](https://docs.astral.sh/uv/getting-started/installation/) 管理 Python 依赖（`.python-version` 锁定 Python 3.13，`uv.lock` 锁定依赖版本），前端使用 Node.js 22+：

```powershell
# 1. 同步 Python 依赖（full 包含常用桌面能力；仅跑核心可去掉 --extra full）
uv sync --locked --extra full

# 2. 构建 React 多入口前端（产出 ui/dist：/app/、/admin/、/pet/）
npm --prefix ui ci
npm --prefix ui run build

# 3. 打包全部官方插件（qq / gal / bilibili / study）到 build/official-plugins/
uv run --locked python tools/official_plugins.py --package build/official-plugins

# 4. 启动 PySide6 桌面应用（也可无头运行：uv run --locked main.py web）
uv run --locked --extra full main.py
```

> **提示**：
> - 官方插件（`qq`、`gal`、`bilibili`、`study`）遵循摘要校验机制（[ADR 0014](docs/decisions/0014-official-plugin-packages.md)），不会直接从 `plugins/` 源码载入。打包后在「设置 → 插件」点击安装并重启即可生效。
> - 前端热更新开发：在 `ui/` 运行 `npm run dev` 后，设置环境变量 `PERSONAI_TASK_CANVAS_URL=http://127.0.0.1:5173`。
> - 桌宠空间依赖 `PySide6.QtWebEngineWidgets`；官方完整 `PySide6` wheel 通常已包含，若导入失败请安装同版本 `PySide6-Addons`。

### 方式四：Electron 薄壳启动（WebGL Live2D 桌面体验）

如果你想使用更轻快的 WebGL Live2D 渲染与像素级透明穿透，可以直接用仓库内置的 `desktop-electron/` 薄壳（自动托管 `main.py web` 后端并复用 `ui/dist`，无需引入额外前端框架，详见 [desktop-electron/README.md](desktop-electron/README.md)）：

```powershell
# 1. 准备本地离线 Cubism Core（下载至 build/vendor/，不进入 Git 源码）
uv run --locked python tools/fetch_live2d_cubism_core.py

# 2. 构建多入口 React 前端（/app/、/admin/、/pet/）
npm --prefix ui run build

# 3. 安装并启动 Electron 薄壳
npm --prefix desktop-electron install
npm --prefix desktop-electron start
```

#### 可选能力 Extras

使用 `uv sync --locked --extra <name>` 按需组合，`full` 包含除 `decision` 外的全部常用桌面能力：

| Extra | 能力说明 |
| --- | --- |
| `qq` | NapCat、LLOneBot / OneBot v11 QQ 私聊与群聊 |
| `web` | 联网搜索与网页正文抽取 |
| `live2d` | Live2D GPU 渲染（OpenGL + `live2d-py`） |
| `memory` | FAISS 向量检索加速（另提供 `local-memory` 本地 CPU 向量模型） |
| `speech` | `sherpa-onnx` 本地语音识别与 Edge TTS |
| `vision` | 屏幕截图与视觉感知 |
| `automation` | 桌面界面自动化与本地 RapidOCR |
| `study` | `pypdf` PDF 文档读取与导入 |
| `security` | 系统密钥环（`keyring`）支持 |
| `decision` | 可选 Laya 本地决策接口（CPU PyTorch，默认关闭，需单独安装） |

依赖更新、环境迁移与导出细节见 [uv 环境管理](docs/python-environment.md)。

---

## Windows 便携版

便携版使用 PyInstaller `onedir` 模式构建（QWebEngine 资源保留在 `_internal/`，启动更稳定）。默认生成核心版，可按需附加能力组：

```powershell
uv sync --locked --group build

# 默认核心版
powershell -ExecutionPolicy Bypass -File tools\build_portable.ps1

# 附带常用桌面能力
powershell -ExecutionPolicy Bypass -File tools\build_portable.ps1 `
  -Features live2d,speech,vision,qq,web,memory
```

可选 `Features`：`api`、`qq`、`web`、`live2d`、`speech`、`vision`、`automation`、`memory`。未选择的重量级依赖会自动从 PyInstaller 分析中排除。

产物位于 `dist/PersonAI/` 并压缩为 `release/PersonAI-0.3.0-windows-portable.zip`。目录含 `portable.flag` 时数据写入同级 `.personai/`；移除该标记后改用 `%LOCALAPPDATA%\PersonAI`。

> 打包同时会校验并打包受限插件运行时（`build/vendor/python-runtime/`，详见 [ADR 0008](docs/decisions/0008-windows-sandboxed-plugin-execution.md)）。推送 `v*` 标签或手动运行 `.github/workflows/release.yml` 可在 GitHub Actions 中自动下载校验该运行时并产出 Windows 便携版与无头服务端归档。

---

## 语音输出与 Agent 会话接口

### 语音输出

在设置页「**语音与听写**」中切换合成引擎，修改在下一次朗读时即时生效：
- **Edge TTS**：零配置默认项。
- **GPT-SoVITS**：本机启动官方 `api_v2` 服务（默认 `http://127.0.0.1:9880`），选择参考音频与逐字参考文本后，点击「试听」可实时验证合成与主桌宠口型同步。失败时**不会**静默回退到在线 Edge TTS，避免本地隐私文本外泄。

### QQ 渠道与本地 Agent API

- **QQ 接入（官方插件）**：在设置页「**插件 → QQ 连接**」卡片原地展开，配置 NapCat / LLOneBot 的 OneBot v11 WebSocket 地址、机器人与主人账号；支持私聊、白名单群聊、潜水插话与 QQ 表情包库管理，群内严格隔离私人记忆与本机敏感操作。详见 [QQ 渠道说明](docs/qq-channel.md)。
- **同进程 FastAPI + WebSocket**：与桌宠共享同一个 `AgentHost` 与 `EventBus`，默认仅绑定 `127.0.0.1` 并按需随管理后台或 `main.py web` 启动。如需常驻开放独立 Agent API，可在 `.personai/app-config.json` 中配置（或使用 `PERSONAI_AGENT_API_*` 环境变量）：

```json
{
  "agentApi": {
    "enabled": true,
    "host": "127.0.0.1",
    "port": 8765,
    "allowLan": false
  }
}
```

未指定 `apiToken` 时会自动在 `.personai/agent-api-token` 生成高熵令牌；HTTP 使用 Bearer 鉴权，WebSocket 使用 Bearer 换取 30 秒单次 ticket。**请勿将 `allowLan=true` 暴露在公共 Wi-Fi 或不可信网络**（当前未内置 TLS，详见 [SECURITY.md](SECURITY.md)）。

---

## 架构总览

```text
PySide6 桌宠 / 语音 (desktop/) ─────┐
Electron 薄壳 (/app/ /admin/ /pet/) ┼─→ channels/ (ConversationBridge / RouteManager)
QQ 官方插件 / 无头 Web / Agent API ─┘              │
                                                   ▼
                                 agent/ (HarnessRuntime → AgentHost → ChatApiRuntime)
                                   ├── providers/         多协议适配、有序备用回退 & 只读审阅模型
                                   ├── prompts/           稳定段进 system（前缀缓存），动态段后置
                                   ├── tools/ + security/ + platform_adapter/  能力契约、审批与沙箱
                                   ├── memory/ + learning/ 长期事实、FTS5/FAISS 召回、教材 BM25
                                   └── metrics/           Token、费用与缓存命中率统计

后台常驻服务 (services/) → perception/ (代码监听、屏幕感知、本地 OCR、隐私免打扰)
```

### 目录结构

```text
main.py                  Python 应用入口（桌面端与 `main.py web` 无头模式）
personai/                主应用后端（模块化单体，分层依赖受 import-linter 与导入环上限 ≤ 9 约束）
  app.py / config.py     启动组装、生命周期管理与应用路径配置
  agent/                 会话状态机、上下文压缩、执行、授权、证据与验收
  channels/              公共会话入口、渠道路由与传输适配
  providers/             模型协议、传输、客户端、回退路由与可选本地推理
  speech/                本地/云端语音识别、TTS 合成与播放状态机
  perception/            代码监听、屏幕感知、窗口识别、隐私免打扰与 OCR
  prompts/               主桌宠身份、角色/知识加载与提示词协议
  tools/ + security/ + platform_adapter/  统一能力接口、权限策略与 AppContainer 沙箱
  plugins/               内置服务宿主、官方插件核对载入、MCP 插件与 Pack 加载器
  memory/ + learning/    长期事实、对话召回、向量检索、教材索引与成长记录
  workspace/ + metrics/  工作区、任务卡、定时委托、观察日常与用量统计
  desktop/ + admin/      Qt 桌宠、Live2D、WebChannel 与 Web 管理后台 API
  services/ + backups/ + common/  常驻服务、备份恢复与基础设施
ui/                      React 18 + TypeScript + Vite 多入口前端（/app/ 工作台、/admin/ 设置、/pet/ Live2D 桌宠）
desktop-electron/        轻量 Electron 桌面薄壳（托管 main.py web + WebGL Live2D 穿透桌宠与跨屏记忆）
plugins/                 官方插件源码（qq/、gal/、bilibili/、study/），打包校验后以 personai_official.* 载入
roles/                   主桌宠分层人设模板
packaging/               Windows PyInstaller 打包配置
tools/                   构建、静态门禁（check.py）、官方插件打包与诊断脚本
examples/                第三方 MCP 插件示例
docs/                    VitePress 开发文档站与 31 篇架构决策记录（ADR 0001–0031）
anon_harness/            [独立实验模块] Rust 原生动态库插件宿主与 TUI 外壳
```

> **关于 `anon_harness/`**：仓库中包含一个独立构建的 Rust Cargo Workspace（`anon_harness/`，含 `harness-api`、`harness-core`、`harness-local` 与示例插件），用于探索跨 dylib C ABI 的原生插件宿主、本地进程内模型与全屏 `ratatui` TUI 代理。它与 Python 主程序**完全解耦、互不导入源码**，也不影响 Python 主线的日常开发与使用；其早期模型层原型保留在 Git 历史提交 `fd9a3c7`。详见 [harness 模块](docs/harness.md)。
> （注：`personai/agent/harness.py` 是 Python 任务控制模块，与 Rust `anon_harness/` 同名但无关。）

---

## 数据目录与备份

源码运行时数据默认位于 `<项目根>/.personai/`；便携版位于 `PersonAI.exe` 同级 `.personai/`；非便携打包版位于 `%LOCALAPPDATA%\PersonAI`。环境变量 `PERSONAI_DATA_DIR` 拥有最高优先级。

| 文件 / 目录 | 说明 |
| --- | --- |
| `model-providers.json` / `provider-secrets.json` | Provider 元数据（无明文密钥）与 Windows DPAPI 加密密文 |
| `app-config.json` / `sidecar-config.json` | 应用配置、统一默认模型、感知与免打扰设置 |
| `agent-sessions.db` / `agent-api.db` | Agent 会话、轮次、事件日志、证据与幂等回执 |
| `skills/` / `packs/` / `live2d-models/` | 标准技能（`SKILL.md`）、领域 Pack 与用户导入的 Live2D 模型 |
| `electron-window-state.json` | Electron 薄壳桌宠跨屏坐标与缩放状态 |
| `logs/personai.common.log` | 轮转调试日志（1 MB × 3） |

设置页 → **高级与系统 → 数据备份** 支持一键导出/上传 ZIP 备份，并在下次启动时执行预检与失败自动回退（详见 [备份与恢复](docs/backup-and-recovery.md)）。遇到异常需要反馈 Issue 时，可在 **高级与系统 → 服务状态** 点击 **「导出脱敏诊断包」**，自动打包系统环境、脱敏配置与最近日志（自动剔除 API Key、令牌、聊天记录与记忆库）。

---

## 文档、测试与贡献

- **开发文档站**（VitePress）：
  ```bash
  npm --prefix docs ci && npm --prefix docs run dev   # http://localhost:5173
  ```
- **Rust 接口参考**（仅涉及 `anon_harness/` 时）：
  ```bash
  cargo doc --manifest-path anon_harness/Cargo.toml --no-deps --open
  ```
- **静态检查与自动化测试**：
  - Python 静态门禁（Ruff 缺陷、分层契约、最大导入环 ≤ 9、官方插件与系统访问检查，见 [ADR 0031](docs/decisions/0031-import-cycle-batch-three.md)）：
    ```powershell
    uv run --locked --only-group lint tools/check.py
    ```
  - 公开 Python 核心单元测试（跨平台、无 Qt、离线脱敏套件，随 `.github/workflows/ci.yml` 在 CI 运行）：
    ```powershell
    uv run --locked python -m unittest discover -s tests/ci -v
    ```
  - 前端构建与 Vitest 单元测试：`npm --prefix ui run build && npm --prefix ui test`
  - Electron 薄壳单测：`npm --prefix desktop-electron test`
  - 其余本机完整回归套件（`tests/test_*.py`、`tools/run_tests.py`）暂留开发者本机，已有本地套件的环境可使用 `uv run --locked --extra full tools/run_tests.py` 分进程隔离运行。
- **参与贡献**：请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)、[开发与协作规范](docs/development-standards.md) 与 [代码结构与开发入口](docs/project-structure.md)；AI 编码助手约定见 [AGENTS.md](AGENTS.md)。

---

## 开源协议、合规说明与致谢

本项目源代码基于 [MIT License](LICENSE) 开源。

使用或二次分发包含第三方依赖的构建产物时，请一并遵守对应上游组件许可条款：
- **PySide6** 遵循 LGPLv3 / 商业双许可；**Electron** 遵循 MIT 许可；可选语音依赖 **edge-tts** 遵循 LGPLv3。
- **Live2D Cubism SDK / 模型资源** 遵循 Live2D Inc. 许可协议与各模型作者的使用条款；本仓库不内置受版权限制的第三方 Live2D 模型文件。
- **内置角色占位素材** 来自 [Kenney Shape Characters](personai/assets/companions/KENNEY_SHAPE_CHARACTERS_LICENSE.txt)（CC0 1.0）。
- **外部渠道与合规说明**：QQ（OneBot v11 客户端）与 B 站等渠道均为可选扩展插件，默认关闭或只读，不内置也不维护任何第三方客户端逆向、注入或绕过风控的程序；使用时请仅限个人合规用途并遵守对应平台服务条款。
- **致谢**：主题预设色板灵感参考了 [KroMiose/nekro-agent](https://github.com/KroMiose/nekro-agent)。
