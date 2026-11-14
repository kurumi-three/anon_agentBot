# PersonAI Assistant

本地优先的桌面 AI 助手,以桌宠形态常驻桌面。通用底座 + Packs 扩展:核心只做
模型接入、上下文感知、记忆、多 Agent 能力协作,领域能力(如 Unity 开发、写作)通过
Pack 挂载,不硬编码进核心。

Python + PySide6 实现,Windows 优先、跨平台可移植。前身是 Electron/Next.js
原型(同构 `.personai/` 数据目录,迁移无成本)。

参与开发请先阅读 [贡献指南](CONTRIBUTING.md) 和 [开发与协作规范](docs/development-standards.md)。
编码助手从 [AGENTS.md](AGENTS.md) 获取仓库约定；模块职责见 [代码结构与开发入口](docs/project-structure.md)。

## 功能

- **桌宠**:Live2D 模型渲染(可选,需 GPU;未配置或初始化失败时显示无需图片的占位外观),
  托盘常驻,关窗不退出。
  聊天区默认显示最近两段对话；更早气泡会逐渐淡出，但记录仍保留，可用鼠标滚轮向上恢复查看。
  最近气泡停留一段时间后也会淡出；新消息追加到底部并自动滚动，长文本自动换行，不会被立绘或输入栏遮挡。
- **统一桌宠空间**:只有一个持续存在的主桌宠和一套长期人设；需要推进任务时，
  主桌宠可调度能力帮手进行讨论或委派。思考、讨论、执行、等待、交付和失败都是
  任务运行状态，不是可切换人格。
- **上下文感知**(注入对话提示词):
  - 代码监听:watchdog 监听活跃项目文件改动 → `.personai/code-context.json`;
  - 屏幕感知:定时截图 + vision 模型生成画面摘要 → `.personai/vision-context.json`
    (默认关闭,「模型设置 → 屏幕感知」开启);
  - 按用户设置进行前台窗口与全屏识别。
- **看见并听见你**:可选屏幕感知让桌宠理解当前画面；聊天框麦克风录音后
  默认由本地 sherpa-onnx 中文模型识别，说完停顿后自动发送；也可切换到
  OpenAI 兼容语音转写接口。常驻监听默认关闭；开启后可配置“小喵/悠小喵”
  唤醒词。打字发送后暂停自动开麦，点击麦克风恢复语音输入。
  回复支持 Edge TTS 或本地 GPT-SoVITS，并继续驱动 Live2D 口型；朗读期间根据
  KWS 可用性选择带唤醒门监听或暂停监听，文字输入状态下不会自动开麦。
- **隐私与免打扰**：可选的全屏免打扰与截图排除应用，不按游戏或厂商维护名单；托盘保留手动关闭感知和隐藏桌宠。
- **能力目录与本地建议**:内置工具和已启用插件通过统一注册表描述能力、参数与确认要求,
  新能力通过工具目录接入。Laya 本地模型与显式调用接口保留，当前不自动参与聊天、任务或启动预热；工具由聊天模型选择。详见 [工具选择与本地模型接口](docs/triage.md)。
- **长期记忆**:对话中提出事实候选，用户确认后才写入 `.personai/memory/long-term.json`；过往对话和当前会话摘要分别管理。
- **知识库与角色**:可选的本地 `knowledge/` 存用户知识(对话时按关键词命中注入提示词,不提交 Git、不随发行包分发),
  `study/` 存教材讲义等大体量资料(不注入,桌宠用 `search_study` 按 BM25 相关度
  检索后引用;PDF 可拖给桌宠导入,带公式的资料建议装 MinerU,见 `study/README.md`),
  `roles/` 以 system / identity / soul / style 分层定义唯一主桌宠人设，
  `.personai/packs/` 挂载领域 Pack(示例:unity-dev、writing-assistant)。
  长期记忆中的「项目上下文」按当前活跃工作区隔离,切换项目不会串味。
- **Provider 无关**:任意 OpenAI 兼容 `/v1` 接口,可保存多个 provider，
  UI 内选择一个统一默认 provider。

## 快速开始

本地插件入口：**设置 → 插件**，支持从文件夹/ZIP 安装可信 Python MCP 工具包。
可先安装页面里的「文本示例」，确认启用后由同一个桌宠调用；每次工具操作仍需授权。
兼容范围、数据保留及编写方法见 [插件使用与开发](docs/plugins.md)。

性能、后台 OCR 开关、资源日志读法与已知限制见
[性能与资源诊断](docs/performance-and-diagnostics.md)。

使用 [uv](https://docs.astral.sh/uv/getting-started/installation/) 管理 Python、依赖和 `.venv`，
开发解释器由 `.python-version` 固定为 Python 3.13，`uv.lock` 锁定依赖版本。

```powershell
uv sync --locked --extra full
cd ui
npm ci
npm run build
cd ..
uv run --locked python tools/official_plugins.py --package build/official-plugins
uv run --locked --extra full main.py
```

QQ 连接与 Gal 陪玩是官方插件（[0014](docs/decisions/0014-official-plugin-packages.md)），不在主程序里。
上面倒数第二行把它们打成插件包，放在 `build/official-plugins/`；之后在管理后台“插件 → 官方插件”里安装，重启生效。
从旧版本升级时，用过 QQ（有 QQ 设置文件）或没有关闭 Gal 的用户，首次启动会自动安装对应插件。
改了 `plugins/` 下的源码要重新执行这一行再安装；开发时也可设环境变量 `PERSONAI_PLUGIN_SOURCE=dev` 直接从源码载入（不做摘要核对）。

只安装桌面核心和 Web 管理后台时用 `uv sync --locked`，启动用 `uv run --locked main.py`。
也可用 `uv run --locked personai` 启动同一应用。首次启动会打开独立 Web 管理窗口，
用于连接 OpenAI 兼容模型、配置语音和屏幕感知；云端 API Key 使用 Windows DPAPI 加密保存。
托盘和桌宠空间的设置入口共用管理窗口，详见 [Web 管理后台](docs/admin-web.md)。

可选能力用 `--extra` 选择，可重复传入。`full` 包含常用桌面功能，`decision` 单独安装：

| extra | 能力 |
| --- | --- |
| `qq` | NapCat、LLOneBot / OneBot v11 QQ 私聊与群聊 |
| `web` | 联网搜索与网页正文抽取 |
| `live2d` | Live2D 渲染 |
| `memory` | FAISS/HNSW 向量检索加速 |
| `speech` | sherpa-onnx 语音输入与 Edge TTS |
| `vision` | 截图与屏幕感知 |
| `automation` | 界面自动化与 OCR |
| `study` | pypdf 文档读取 |
| `security` | 系统密钥环支持 |
| `decision` | Laya 本地决策接口，默认关闭；CPU PyTorch |

例如 `uv sync --locked --extra memory --extra speech`。更新依赖、导出兼容文件、运行测试和
迁移旧环境见 [uv 环境管理](docs/python-environment.md)。

**桌宠空间**依赖 `PySide6.QtWebEngineWidgets`（QWebEngineView 加载 `ui/`
React/Vite 界面）；官方完整 `PySide6` wheel 通常已含 WebEngine。若 `import` 失败,请安装
与 PySide6 版本对齐的 `PySide6-Addons`,或重装完整 PySide6。前端开发:

```powershell
cd ui
npm install
npm run build   # 产出 ui/dist,主程序自动加载
# 开发热更: npm run dev 后设 PERSONAI_TASK_CANVAS_URL=http://127.0.0.1:5173
```

## Windows 便携版

便携版使用 PyInstaller `onedir`，QWebEngine 的进程和资源文件会保留在
`_internal/`，比单文件模式启动更稳定。构建环境先安装核心、需要随包携带的可选
能力及构建依赖，然后执行：

```powershell
uv sync --locked --group build
powershell -ExecutionPolicy Bypass -File tools\build_portable.ps1
```

脚本会先构建 `ui/dist`，再生成 `dist/PersonAI/`，并压缩为
`release/PersonAI-0.3.0-windows-portable.zip`。目录中的 `portable.flag` 让运行时
数据写到 exe 同级 `.personai/`；移除该标记后，打包程序改用
`%LOCALAPPDATA%\PersonAI`。构建脚本先按锁文件同步打包工具和选定的可选能力，
再使用项目 `.venv` 打包。默认生成核心版；需要附带可选能力时显式选择：

```powershell
powershell -ExecutionPolicy Bypass -File tools\build_portable.ps1 `
  -Features live2d,speech,vision
```

可选值：`api`、`qq`、`web`、`live2d`、`speech`、`vision`、`automation`、`memory`。
即使构建环境安装了其他大型依赖，未选择的组也会从 PyInstaller 分析中排除。

## 语音输出

在「模型与能力 → 语音输出」中选择合成引擎。Edge TTS 是零配置默认项；
GPT-SoVITS 需要先在本机启动官方 api_v2 服务（默认
`http://127.0.0.1:9880`），再选择参考音频并填写与音频逐字对应的参考文本。
设置会在下一次朗读时生效，不需要重启桌宠。

“服务状态”右侧刷新按钮只检查引擎端点是否可达；“试听”输入框右侧播放按钮会
使用当前尚未保存的配置完成真实合成、播放和主桌宠口型同步。试听期间同一按钮
变为停止按钮。只有试听成功才能确认 GPT-SoVITS 音色模型和参考音频都可用。

GPT-SoVITS 模式不会在本地服务失败后自动转发到 Edge，避免用户选择本地语音后
意外把待朗读文本发送到在线服务。音色模型训练仍在独立的 GPT-SoVITS 项目中完成；
本项目只负责调用推理服务、播放音频和驱动口型。

## Agent 会话接口

QQ 私聊和群聊提供可选的本机 OneBot v11 接入：在「设置 → 外部连接 → QQ」配置 NapCat 或
LLOneBot 的 OneBot v11 WebSocket 地址、机器人账号、主人账号和口令；不依赖 AstrBot，
也不需要启用下面的 HTTP API。
支持文字、图片、连续对话、状态、停止和新对话。群聊需配置群白名单，默认仅响应 @机器人，
可搜索网页、回忆本群历史；群内不开放私人记忆、本机操作或工具授权。
安装与安全边界见 [QQ 渠道说明](docs/qq-channel.md)。

核心依赖已包含 FastAPI、uvicorn 和 WebSocket。桌面进程通过同进程 FastAPI + WebSocket
服务，读取会话/增量消息、创建或续问
单 Agent、取消运行会话，以及把任务放进桌宠空间的收件箱。当前供桌面端和本地
开发客户端复用，手机端适配留到后续阶段。服务与桌宠共用同一个
`AgentHost` 和 EventBus，不会另起一个争用 SQLite 的业务进程。

网络服务默认只绑定 `127.0.0.1`；打开 Web 管理后台会按需启动服务。独立 Agent API 的自动启动默认关闭。开发期可在
`.personai/app-config.json` 合并以下配置：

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

未显式配置 `apiToken` 时，会在 `.personai/agent-api-token` 生成并复用高熵 Token；
Token 不会写入日志或 WebSocket URL。HTTP 业务接口使用 Bearer 鉴权，WebSocket
先用 Bearer 换取 30 秒、单次消费的 ticket。也可用环境变量覆盖：

```text
PERSONAI_AGENT_API_ENABLED
PERSONAI_AGENT_API_HOST
PERSONAI_AGENT_API_PORT
PERSONAI_AGENT_API_TOKEN
PERSONAI_AGENT_API_ALLOW_LAN
```

`allowLan=true` 只是受信任局域网的显式开发开关，当前尚未提供 TLS。手机配对、
HTTPS/WSS 和证书指纹固定尚未实现，因此不要把端口开放到公共 Wi-Fi、互联网或
不可信局域网。运行中多 Agent Discussion 也暂不支持即时插入新要求；客户端应等待
安全检查点，当前接口会明确返回能力边界错误，而不会只写数据库假装运行中的讨论引擎已经收到。

## 数据目录

源码运行时数据默认存 `<项目根>/.personai/`；便携版存 exe 同级 `.personai/`；
没有 `portable.flag` 的打包程序使用 `%LOCALAPPDATA%\PersonAI`。环境变量
`PERSONAI_DATA_DIR` 在所有模式下拥有最高优先级。

| 文件 | 内容 |
| --- | --- |
| `model-providers.json` | Provider 元数据，不保存明文 API Key |
| `provider-secrets.json` | Windows DPAPI 密文，只能由当前 Windows 用户解密 |
| `app-config.json` | 应用配置与统一默认 provider 选择 |
| `discussion-members.json` | 帮手的职责、工作方式、介入条件、模型与形象配置；主桌宠人设仍由 `roles/` 管理 |
| `agent-sessions.db` | Agent Session、Turn、Message、共享资源与历史 Handoff 记录 |
| `agent-api.db` | Agent API 创建命令的持久幂等回执 |
| `agent-api-token` | 本地生成的高熵 API Token（不要分享或提交） |
| `sidecar-config.json` | 感知模块配置(屏幕感知开关、间隔等) |
| `code-context.json` / `vision-context.json` | 感知快照(消费端按新鲜度门读取) |
| `packs/` | 领域 Pack |
| `live2d-models/` | 在“桌宠 → 外观”导入的 Live2D 模型（备份默认不包含） |
| `logs/personai.common.log` | 文件日志(DEBUG,轮转 1MB×3;控制台仅 INFO) |

Web 管理后台 → **系统 → 备份**：手动下载配置、记忆和运行记录的 ZIP 备份
（保留配置、插件和项目登记）。同页可以上传 ZIP、检查内容并安排下次启动恢复。
恢复覆盖同名文件，保留其他文件；开始前自动另存当前数据，失败或中断后回退。
使用步骤及限制见 [备份与恢复](docs/backup-and-recovery.md)。

## 模块与目录结构

仓库由两个独立构建的模块组成：**主模块**（仓库根，Python + uv）负责桌宠助手本体，
**harness 模块**（`anon_harness/`，Rust cargo workspace）是一套自研的 agent harness，
两者不互相导入源码，交互契约尚未定型，详见 [harness 模块](docs/harness.md)。
harness 当前是**原生动态库插件宿主**：宿主加载插件、维护服务注册表并转发查找，
业务能力由插件提供；宿主内置可被插件接替的 `harness:event` 事件服务，宿主与插件都通过服务接口取用。
模型层代码暂存于 `harness-backup/`。
宿主自带一个**全屏 TUI 启动代理**（`cargo run -p harness-core` 即进入）：两栏界面 ——
左栏上为对话记录、下为输入框，右栏为信息栏（占位）；对话层尚未接线，`Enter` 提交只回占位响应。

```text
main.py                  应用入口
personai/
  app.py                 启动组装、服务接线和退出
  config.py              应用路径与基础配置
  agent/                 会话、执行、授权、证据和验收
  channels/              公共会话入口、渠道路由和 QQ 适配
  providers/             模型协议、传输、客户端与可选本地推理
  speech/                语音识别、合成和播放
  perception/            代码监听、屏幕感知和桌面上下文
  prompts/               主桌宠身份、角色/知识加载和提示词协议
  workspace/             项目登记、帮手配置、任务卡和定时任务
  learning/              学习流程、资料导入、检索和成长记录
  memory/                记忆、决策卡、日记和向量索引
  metrics/               用量记录、报表聚合和统计时间口径
  common/                存储、日志、生命周期与诊断
  desktop/               Qt 桌宠、窗口、托盘和 WebChannel
  admin/                 Web 管理接口与窗口承载
  services/              常驻服务启动、停止和接线
  tools/                 工具注册、执行循环和权限
  plugins/               内置服务插件、官方插件的核对与载入、可执行插件与领域 Pack 加载
  backups/               备份、恢复预检和回退
  assets/、skills/        内置素材和技能资源
ui/                      React/TypeScript 桌宠空间与管理后台
roles/                   主桌宠的分层人设
knowledge/、study/        可选本地资料（资料不入库）
tests/                   本地 Python 测试（不入库）
tools/                   构建、诊断与资料导入工具
plugins/                 官方插件源码（qq/、gal/），按官方目录核对后以 personai_official.<名> 载入
packaging/               Windows 打包配置
examples/                通用插件示例
docs/                    开发文档站
anon_harness/                 独立 Rust workspace
```

模块职责、依赖方向和旧路径对应关系见 [代码结构与开发入口](docs/project-structure.md)；
harness 模块的构建方式与边界见 [harness 模块](docs/harness.md)。

主模块的 `personai/agent/harness.py` 是任务规格与控制子系统，与 Rust `anon_harness/` 模块同名但无关。

## Prompt 结构

主桌宠长期身份仍由 `roles/personal-work-partner/` 管理。内部能力帮手不保存
独立人格或原始 System Prompt；界面中的职责预设会被渲染成结构化工作配置。

多 Agent 运行时按顺序组合：

1. `personai/prompts/protocols/base-agent.md` 的稳定运行边界；
2. coordinator / worker 阶段协议；
3. Session ID、当前委托、参与 Agent、历史参考与共享资源；
4. 放在最后的严格输出契约。

最终收敛阶段才重新注入主桌宠人设，并通过 `final-delivery.md` 向用户交付。

## 文档

- **开发文档站**（VitePress，源码就是仓库里的 Markdown）：

  ```bash
  cd docs && npm install && npm run dev      # http://localhost:5173
  ```

- **Rust 接口参考**（rustdoc）：宿主交互类示例用 `no_run` 保证可编译，纯语义类示例会真实运行：

  ```bash
  cargo doc --manifest-path anon_harness/Cargo.toml --no-deps --open
  ```

- **服务接口用法**（接口即 key、优先级接替、已知限制与可运行示例）：
  [服务接口参考](docs/service-api.md)
- **harness 模块契约**（ABI 版本、插件元数据、生命周期）：[harness 模块](docs/harness.md)

## 测试

Python 测试统一放在本地 `tests/`；前端测试保留在对应源码旁。独立测试、冒烟与基准脚本及报告只保留在开发者本机，
不随 Git 仓库发布。全新克隆可按安装说明运行程序和构建前端；测试套件缺失应记录为未执行。
现有 Rust 源码内嵌测试保留。

已保留本地 Python 套件的环境可使用 unittest 隔离运行器，每个模块单独进程与临时数据目录，
避免 Qt 生命周期互相干扰或使用真实聊天配置：

```powershell
uv run --locked --extra full tools/run_tests.py
uv run --locked --extra full tools/run_tests.py tests.test_conversation_bridge
```

前端在 `ui/` 执行 `npm run build`；有本地测试文件时另执行 `npm test`。验证约定见 [开发规范](docs/development-standards.md#6-按影响范围验证)。
