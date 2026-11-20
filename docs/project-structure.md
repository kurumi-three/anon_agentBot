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
早期模型层历史原型已从工作树移除，如需追溯见 Git 提交 `fd9a3c7`；新功能一律进入活跃模块。

## 选择代码位置

| 子包 | 放什么 | 主要入口 |
| --- | --- | --- |
| `agent/` | 会话、任务执行、授权、证据、验收与内部运行时 | `harness.py`、`host.py`、`runtime_turn.py`、`startup_recovery.py`、`runtimes/chat_api.py` |
| `channels/` | 桌面/QQ 公共会话入口、渠道绑定、路由与协议传输适配器 | `conversation_bridge.py`、`conversation_contracts.py`、`route_manager.py`、`qq_channel.py`、`transports/` |
| `providers/` | 统一模型服务、配置选择、协议注册和传输 | `model_service.py`、`model_config.py`、`registry.py`、`adapters.py`、`requests.py`、`provider_transport.py` |
| `speech/` | 识别、语音合成、播放与取消 | `speech_input.py`、`tts_engines.py`、`voice.py` |
| `perception/` | 代码/视觉监听、窗口识别、隐私与免打扰、上下文读取和本地 OCR | `code_watcher/`、`vision_watcher/`、`context_provider.py`、`ocr_service.py` |
| `prompts/` | 主桌宠身份、角色/知识加载、提示词与协作协议 | `assistant_identity.py`、`prompt_builder.py`、`protocols/` |
| `workspace/` | 项目登记、帮手配置、任务卡、书桌笺和定时任务 | `workspaces.py`、`members.py`、`task_service.py`、`scheduled_tasks.py` |
| `learning/` | 学习工作流、资料导入与检索、项目精读和成长记录 | `workflow.py`、`study_ingest.py`、`study_index.py`、`growth.py` |
| `memory/` | 事实、习惯、对话召回、决策卡、日记和向量索引 | `facts.py`、`recall.py`、`store.py`、`decision_cards.py`、`diary.py` |
| `metrics/` | Token 用量、报表聚合和统一时间口径 | `usage.py`、`usage_store.py`、`stats.py`、`reporting_time.py` |
| `common/` | 存储、日志、配置辅助、生命周期和诊断 | `storage.py`、`settings_store.py`、`event_bus.py`、`lifecycle.py` |
| `desktop/` | Qt 窗口、托盘、桌宠外观和 WebChannel | `pet_window.py`、`chat_panel.py`、`voice_flow.py`、`task_window.py`、`workspace_manager.py` |
| `admin/` | Web 后台接口、管理服务和窗口承载 | `api.py`、`management.py`、`desktop.py` |
| `services/` | 常驻服务的启动、停止和业务接线 | `plugin_host_service.py`、`agent_api_service.py`、`vision_watcher_service.py` |
| `tools/` | 模型可调用工具、执行循环和权限 | `registry.py`、`capabilities.py`、`loop.py`、`policy.py` |
| `plugins/` | 内置服务生命周期、官方插件的核对与载入、MCP 工具插件与声明式 Pack | `host.py`、`context.py`、`official.py`、`official-plugins.json`、`package_hooks.py`、`builtins/`、`manager.py`、`pack_loader.py` |
| `backups/` | 归档检查、恢复预检、启动恢复和回退 | `archive.py`、`restore.py` |

根目录 `tools/` 是命令行开发工具，`personai/tools/` 是应用内工具能力，两者用途不同。
根目录 `plugins/` 是官方插件的源码（`qq/`、`gal/`，决定 [0014](decisions/0014-official-plugin-packages.md)），不属于 `personai` 包：应用按随程序发布的 `personai/plugins/official-plugins.json` 核对后，以 `personai_official.<名>` 载入；核心模块不导入它们。源码运行与便携版一样只载入已安装的包：先用 `python tools/official_plugins.py --package build/official-plugins` 生成，再在管理后台安装（或由升级迁移自动安装）；开发脚本与测试用 `official.load_sources_for_development()`。改动插件源码后用 `python tools/official_plugins.py` 重新生成目录。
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

QQ 表情扩展分别位于 `plugins/qq/emoji.py`（受管素材库）、`plugins/qq/emoji_delivery.py`
（会话归属与发送前校验）、`plugins/qq/emoji_tools.py`（模型工具）、`plugins/qq/admin_emoji.py`（管理接口）和
`ui/src/admin/QQEmojiLibrary.tsx`（导入与标签管理）。`plugins/qq/emoji_sync.py` 绑定已认证的 QQ 连接，
负责收藏读取、限量下载与可取消同步；`plugins/qq/emoji_classification.py` 负责按需视觉分类与用量归属；
`ui/src/admin/QQEmojiTools.tsx` 展示发送状态、回执与分类操作。后台复用管理任务机制。图片发送复用 `QQStore` 的持久 outbox，
不创建独立模型循环或绕过渠道权限。
`plugins/qq/emoji_search.py` 对已标注素材进行本地场景文本检索；`plugins/qq/emoji_tools.py` 将
`search_emojis` 的候选绑定到当前工具回合，再校验 `send_emoji(candidate_id)`。
两个工具共用已有发送授权；检索无额外模型请求，发送继续复用持久 outbox 与冷却规则。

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
外部渠道的协议传输放在 `channels/transports/`，只负责连接、请求回包和原始事件；
QQ 私聊与群聊路由负责账号/群白名单、去重、会话绑定与工具边界。当前 OneBot v11 正向
WebSocket 适配器可连接 NapCat、LLOneBot 等不同 QQ 接入端；此应用内接口尚未接入
Python 插件市场动态加载。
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

`agent/memory_service.py` 是 Host 与 ContextService 共享的记忆任务所有者，`plugins/builtins/memory.py` 负责激活与停止。
`memory/recall.py` 保留情节记录和检索；`memory/summary.py` 只负责摘要生成，读取缓存与提交任务在服务入口分开。
`agent/learning_policy.py` 负责主人学习资格，`agent/conversation_learning.py` 编排一项已接纳的事实与习惯学习工作，不再保存全局线程状态。
情节归纳通过显式资格检查和模型依赖运行，停止超时保留在途资源，阻止重复启用。
`memory/facts.py` 的自动抽取先写入待确认候选，确认后才进入长期事实。
`memory/fact_policy.py` 按事实类型管理时效、日期周期和提示词总长度预算；过期判断不删除原记录。
`memory/local_embeddings.py` 管理可选本地中文向量模型的安装、分块与离线编码；
`services/local_embedding_service.py` 管理其本机 HTTP 子进程，与普通向量接口共用 `memory/embeddings.py`。管理后台分别提供召回设置、会话压缩和待确认记忆入口。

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
| `personai.provider_client` / `personai.providers.provider_client` | 配置类型与选择改用 `personai.providers.model_config`；模型调用由调用方传入 ModelService；过渡期全局入口为 `personai.services.model_access.get_model_service()` |
| `personai.qq_channel` | `personai.channels.qq_channel` |
| `personai.speech_input` | `personai.speech.speech_input` |
| `personai.study_ingest` | `personai.learning.study_ingest` |
| `personai.storage` | `personai.common.storage` |
| `personai.prompt_protocols` | `personai.prompts.protocols` |
| `sidecar.vision_watcher` | `personai.perception.vision_watcher` |

仓库内的导入、动态 mock 路径和工具脚本已同步更新。自定义外部脚本若直接导入
这些内部模块，需要使用新路径；配置字段、数据文件名和对外接口不随之改名。

权限执行边界位于 `personai/security/execution.py`，凭据路径规则位于 `personai/security/paths.py`。提示词、上下文与后端的分阶段设计见 [架构对照与演进](architecture-reference.md)。


## 上下文服务与模块职责（2026-11-04）

| 模块 | 职责 |
| --- | --- |
| `prompts/service.py` | 生成稳定和动态提示词，提供稳定段指纹 |
| `agent/context_service.py` | 在工作线程绑定会话范围、组装记忆/摘要/学习与动态预算 |
| `agent/session_identity.py` | 解释旧存储命名空间，分开项目、渠道范围和文件根目录 |
| `agent/session_schema.py` | 会话数据库建表及幂等迁移；查询与事务生命周期仍在 sessions |
| `memory/consolidation.py` | 有界历史情节归纳、租约和失败重试 |
| `desktop/chat_rendering.py` | 不依赖 Qt 的文本清理与受控 HTML 投影 |
| `desktop/live2d_library.py` | 不依赖 Qt 的 Live2D 模型库：ZIP 校验导入、模型检查与切换；后台接口在 `admin/live2d.py` |
| `desktop/live2d_profile.py` | 不依赖 Qt 的模型档案：从模型文件读出动作组、表情、开关参数和物理结构，决定情绪与头部角度写到哪个参数 |

`conversation.py` 保留渠道分派和短期历史规则，Host 提供共享上下文服务。
聊天面板通过 `chat_rendering.py` 渲染消息，窗口与语音生命周期仍由面板管理。

2026-11-04 删除了无生产入口的 `services/pet_chat_service.py` 和 `_TaskCollaborationBridge`。
`plugins/gal/gal_commentary_agent.py` 仍被 `tools/auto_play_galgame.py` 调用，继续保留。
2026-11-07 删除了无生产入口的 Host handoff（`handoff_agent` 及只为它存在的 `send_agent`、`share_resource`、
`list_active_peers`）和 handoff 提示词协议；`agent_handoffs` 表与读取接口保留，旧数据仍可显示。
子任务协作以后按档案 A5 设计，不恢复这套实现。

服务插件契约、QQ 与模型协议迁移见 [内置服务插件](service-plugins.md)。`plugins/host.py` 管理可信常驻服务；`plugins/manager.py` 保持 MCP 安装、发现和进程调用职责。
