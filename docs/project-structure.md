# 代码结构与开发入口

主包按业务职责组织。启动入口仍是 `main.py → personai.app.run`，
`personai/` 顶层只保留 `app.py`、`config.py` 和 `__init__.py`。
运行数据仍在原有 `.personai/`，本地资料仍在 `knowledge/` 与 `study/`；
此次目录调整不改数据格式、事件名、HTTP 路由或任务状态。

## 顶层目录

| 位置 | 职责 | 使用方式 |
| --- | --- | --- |
| `main.py`、`personai/` | Python 桌面助手本体 | `uv run --locked --extra full main.py` |
| `ui/` | React/TypeScript 桌宠空间与管理后台 | `npm --prefix ui run build` |
| `roles/` | 通用主桌宠人设 | 分层 Markdown 随程序提供 |
| `knowledge/`、`study/` | 可选的本地知识与教材 | 私人内容不入库；根目录 `knowledge/` 不随发行包分发 |
| `tools/` | 构建、诊断、资料导入工具 | 从项目根目录按功能运行 |
| `packaging/` | Windows PyInstaller 配置 | `tools/build_portable.ps1` |
| `examples/` | 通用插件示例 | 见插件开发文档 |
| `docs/` | 开发与功能文档 | `npm --prefix docs run build` |
| 本地 `tests/` | Python 单元与集成测试 | 不加入 Git；已有套件时用隔离运行器 |
| `anon_harness/` | 独立 Rust 插件宿主 | `cargo build --manifest-path anon_harness/Cargo.toml --workspace --locked` |

Python 主模块与 Rust workspace 各自构建、各自管理依赖，不互相导入源码。
两者的通信契约尚未定型，详见 [harness 模块](harness.md)。
`personai/agent/harness.py` 是 Python 任务控制模块，与 Rust `anon_harness/` 不同。
`harness-backup/` 是历史参考，新功能进入活跃模块。

## 选择代码位置

| 子包 | 放什么 | 主要入口 |
| --- | --- | --- |
| `agent/` | 会话、任务执行、授权、证据、验收与内部运行时 | `harness.py`、`host.py`、`runtimes/chat_api.py` |
| `channels/` | 桌面/QQ 公共会话入口、渠道绑定与路由 | `conversation_bridge.py`、`conversation_contracts.py`、`route_manager.py`、`qq_channel.py` |
| `providers/` | 模型客户端、协议、请求传输与可选本地推理 | `provider_client.py`、`provider_protocols.py`、`provider_transport.py`、`decision.py` |
| `speech/` | 识别、语音合成、播放与取消 | `speech_input.py`、`tts_engines.py`、`voice.py` |
| `perception/` | 代码/视觉监听、窗口识别、隐私与免打扰和上下文读取 | `code_watcher/`、`vision_watcher/`、`context_provider.py` |
| `prompts/` | 主桌宠身份、角色/知识加载、提示词与协作协议 | `assistant_identity.py`、`prompt_builder.py`、`protocols/` |
| `workspace/` | 项目登记、帮手配置、任务卡、书桌笺和定时任务 | `workspaces.py`、`members.py`、`task_service.py`、`scheduled_tasks.py` |
| `learning/` | 学习工作流、资料导入与检索、项目精读和成长记录 | `workflow.py`、`study_ingest.py`、`study_index.py`、`growth.py` |
| `memory/` | 事实、习惯、对话召回、决策卡、日记和向量索引 | `facts.py`、`recall.py`、`store.py`、`decision_cards.py`、`diary.py` |
| `metrics/` | Token 用量、报表聚合和统一时间口径 | `usage.py`、`usage_store.py`、`stats.py`、`reporting_time.py` |
| `common/` | 存储、日志、配置辅助、生命周期和诊断 | `storage.py`、`settings_store.py`、`event_bus.py`、`lifecycle.py` |
| `desktop/` | Qt 窗口、托盘、桌宠外观和 WebChannel | `pet_window.py`、`chat_panel.py`、`task_window.py`、`workspace_manager.py` |
| `admin/` | Web 后台接口、管理服务和窗口承载 | `api.py`、`management.py`、`desktop.py` |
| `services/` | 常驻服务的启动、停止和业务接线 | `agent_api_service.py`、`qq_channel_service.py`、`vision_watcher_service.py` |
| `tools/` | 模型可调用工具、执行循环和权限 | `registry.py`、`loop.py`、`policy.py` |
| `plugins/` | 可执行插件管理与声明式领域 Pack 加载 | `manager.py`、`marketplace.py`、`pack_loader.py` |
| `automation/` | 窗口控制、输入、截图与 OCR | `window_control.py`、`input_sender.py`、`ocr_service.py` |
| `backups/` | 归档检查、恢复预检、启动恢复和回退 | `archive.py`、`restore.py` |

根目录 `tools/` 是命令行开发工具，`personai/tools/` 是应用内工具能力，两者用途不同。
`personai/prompts/knowledge_loader.py` 是知识加载代码，根目录 `knowledge/` 是本地资料。
`personai/plugins/` 中的可执行插件与声明式 Pack 各有加载器，不混用执行和权限契约。

包的 `__init__.py` 不聚合导入业务模块。新能力按上述职责加入子包，
不要为了省一个导入路径在主包顶层新增转发模块。

## 借鉴 MaiBot 的部分

参考 [MaiBot 源码目录](https://github.com/Mai-with-u/MaiBot/tree/6260d473780afefe58049899cdf051897c3dd06c/src)
中的职责划分，并按本项目的桌面架构映射：

| MaiBot | 本项目 | 对应职责 |
| --- | --- | --- |
| `src/platform_io/` | `personai/channels/` | 外部渠道接入 |
| `src/llm_models/` | `personai/providers/` | 模型协议和传输 |
| `src/prompt/` | `personai/prompts/` | 提示词与模板 |
| `src/common/`、`src/services/` | `personai/common/`、`personai/services/` | 基础设施与服务生命周期 |
| `dashboard/` | `ui/` | 独立前端工程 |
| `pytests/`、`tests/` | 本地 `tests/` | 测试与运行源码分离，本项目测试不上传 |

本项目保留 `personai` 包名、`main.py` 入口与 Windows 打包配置，
使源码运行、命令行入口和桌面构建使用同一套模块路径。

## 调用方向

```text
桌面 / QQ → channels.conversation_bridge → agent.harness
任务空间 / Agent HTTP API ──────────────────┤
                                          └→ agent.host → agent.runtimes.chat_api
                                                          ├→ providers
                                                          ├→ tools / plugins
                                                          └→ memory / metrics
services → perception / speech 等可启停能力
prompts  → 角色、知识、工作区与当前上下文
```

`channels.route_manager` 管理渠道策略和会话归属，`agent.conversation_channel`
绑定不可变的渠道地址并检查调用范围；Host/Runtime 管理执行与取消，界面投递命令、渲染事件。
核心不依赖 Qt 窗口，也不在普通导入时启动设备采集或网络服务。

`perception/` 收纳原 `sidecar/` 的代码与视觉监听库，由 `services/` 在主进程内调用。
现有配置文件仍叫 `.personai/sidecar-config.json`，不用迁移或重新配置。
保留的配置读取策略及数据存储位置不因包名变化而变化。

## 前端与资源

桌宠空间沿 `ui/src/bridge/` 访问 Qt WebChannel；后台沿 `ui/src/admin/api.ts`
访问 HTTP API。浏览器预览 mock 仍只用于明确的预览入口。


| 前端位置 | 职责 | 修改入口 |
| --- | --- | --- |
| `ui/src/App.tsx` | 组装工作区、会话面板、页面上下文与用户动作 | 跨面板编排，不在这里新增页面主体分支 |
| `ui/src/space/registry.ts`、`builtin.tsx`、`use-pages.ts` | 页面及设置落点注册、导航、卸载回退 | 新页面调用 `registerPage()` 并保留返回的卸载函数 |
| `ui/src/space/use-*.ts` | 连接与主题、运行事件、会话详情、派生视图、任务动作、设置请求 | 按生命周期职责修改，沿用已有 bridge 契约 |
| `ui/src/space/*Layout.tsx`、`WorkspaceHeader.tsx`、`SettingsOverlay.tsx` | 会话布局、顶栏与设置容器 | 接收数据和回调，业务生命周期由对应 Hook 管理 |
| `ui/src/components/` | 页面及会话面板组件 | 展示和局部交互；侧栏读取注册定义 |
| `ui/src/space/tool-display.ts`、`builtin-tools.ts` | 工具活动的名称与展示规则 | 不改变后端工具执行或权限 |

每个工作区使用稳定的页面注册表，运行中注册与卸载会同步更新侧栏和页面。
卸载当前页优先回到工作台，没有工作台时选择剩余页面中排序最靠前的一项；
空注册表保留外壳，同 ID 重新注册不会自动抢回已经回退的焦点。
设置分区只声明已有后台页面的默认落点，不会自动创建管理页面或 API。
完整示例和接口边界见仓库中的 `ui/src/space/README.md`，可从 `ui/README.md` 进入。
Python 插件安装器与前端动态模块加载尚未接通，Python 窗口的导航白名单仍需单独维护。

`personai/prompts/protocols/` 的 Markdown 通过包资源接口读取，Python 包和
Windows 打包配置均包含这些协议文件。`roles/`、`personai/skills/`、内置素材
及前端构建产物仍按发行配置收录，个人 `knowledge/` 笔记继续排除。

## 本地验证与路径迁移

独立测试、冒烟和基准脚本不随 Git 仓库提供。已有本地套件时，在根目录运行：

```powershell
uv run --locked --extra full tools/run_tests.py
uv run --locked --extra full tools/run_tests.py tests.test_conversation_bridge tests.test_packaging
```

运行器按模块使用子进程和临时 `PERSONAI_DATA_DIR`，隔离 Qt 生命周期及真实用户数据。
前端构建使用 `npm --prefix ui run build`；本地有前端测试时另运行 `npm --prefix ui test`。
缺失的套件记录为未执行，详见 [开发规范](development-standards.md#6-按影响范围验证)。

原 `personai/test_*.py` 移到本地 `tests/test_*.py`；原感知测试移到
`tests/perception/code_watcher/` 与 `tests/perception/vision_watcher/`。
测试文件名保留，模块前缀统一为 `tests`。

业务模块保持原文件名，按上表加入职责目录。例如：

| 旧导入 | 新导入 |
| --- | --- |
| `personai.provider_client` | `personai.providers.provider_client` |
| `personai.qq_channel` | `personai.channels.qq_channel` |
| `personai.speech_input` | `personai.speech.speech_input` |
| `personai.study_ingest` | `personai.learning.study_ingest` |
| `personai.storage` | `personai.common.storage` |
| `personai.prompt_protocols` | `personai.prompts.protocols` |
| `sidecar.vision_watcher` | `personai.perception.vision_watcher` |

仓库内的导入、动态 mock 路径和工具脚本已同步更新。自定义外部脚本若直接导入
这些内部模块，需要使用新路径；配置字段、数据文件名和对外接口不随之改名。
