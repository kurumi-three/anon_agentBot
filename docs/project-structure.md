# 代码结构与开发入口

本项目按业务职责组织 Python 模块。启动入口仍是 `main.py → personai.app.run`。
目录迁移不改变用户数据位置、数据库表、事件名称、HTTP 路由或任务状态。

## 顶层模块划分

仓库由两个独立构建的模块组成。两个模块各自持有依赖清单与构建配置，
不共享构建产物，也不互相导入源码：

| 模块 | 位置 | 语言 / 构建 | 职责 | 构建入口 |
| --- | --- | --- | --- | --- |
| 主模块 | 仓库根（`main.py`、`personai/`、`pyproject.toml`） | Python / uv | 桌宠助手本体：界面、会话、记忆、工具、管理后台 | `uv run main.py` |
| harness 模块 | `anon_harness/` | Rust 2024 edition / cargo workspace | 独立演进的能力模块，原生动态库插件宿主：`harness-api`（跨 dylib 契约）、`harness-core`（宿主 + 加载器 + 文件/执行默认件）、示例插件 `harness-example-plugin`（cdylib） | `cargo build --manifest-path anon_harness/Cargo.toml` |

主模块不导入 harness 的源码，harness 也不依赖 Python 包。两者的交互方式
（子进程 stdio、本地 HTTP 或原生扩展）尚未定型，定型后写入
[harness 模块](harness.md)，并在本节更新通信契约。

harness 模块内部以「宿主 + 插件」组织：宿主（`harness-core`）负责加载插件、维护服务注册表
与转发查找请求，并内置事件、模型目录、提供商、文件、执行五个默认件；业务能力由插件以服务
形式提供，插件之间互相取用，插件注册同名身份即可接替默认件。
跨 dylib 的边界约束与插件写法见 [harness 模块](harness.md)。

`ui/`、`sidecar/`、`roles/`、`knowledge/`、`study/`、`tools/` 属于主模块的资源与辅助代码，
不单独成模块。

注意区分：`anon_harness/`（Rust 模块）与 `personai/agent/harness.py`（主模块内的任务规格与控制）
是两个不同层次的同名概念，前者是独立模块，后者是主模块的一个业务子系统。

## 主模块模块归属

| 目录 | 职责 | 常用入口 |
| --- | --- | --- |
| `personai/agent/` | 无界面的会话与任务执行核心 | `conversation.py`、`harness.py`、`host.py` |
| `personai/agent/runtimes/` | 模型执行与工具循环适配 | `chat_api.py` |
| `personai/desktop/` | Qt 窗口、输入输出、托盘和 WebChannel | `pet_window.py`、`chat_panel.py`、`task_window.py` |
| `personai/admin/` | Web 后台接口、管理服务与窗口承载 | `api.py`、`management.py`、`desktop.py` |
| `personai/backups/` | 归档校验、恢复预检、启动恢复与回退 | `archive.py`、`restore.py` |
| `personai/memory/` | 事实、习惯、对话摘录、摘要与检索 | `facts.py`、`recall.py`、`store.py`、`vector_index.py`、`summary.py` |
| `personai/tools/`、`plugins/` | 可执行能力及其权限 | `registry.py`、`loop.py`、`manager.py` |
| `personai/services/` | 应用启动的后台服务和渠道接线 | `agent_api_service.py`、`qq_channel_service.py` |

根目录保留应用组装、配置、模型客户端、提示词、知识及尚未另立子系统的公共模块。
`storage.py` 统一原子写入与进程内事务；`provider_transport.py` 管理 HTTP 取消、分阶段超时和单次调用总时限。
现有 `personai/test_*.py` 保留原测试模块名，只更新对实现的引用。
包的 `__init__.py` 不聚合导入业务模块，避免导入一个子系统就启动其他服务。

## 调用方向

```text
desktop / QQ → agent.conversation ┐
任务空间 → agent.harness ─────────┼→ agent.host → agent.runtimes.chat_api → tools / plugins
Agent HTTP API ──────────────────┘       └→ agent.sessions / EventBus
                                        └→ memory（完成后捕获、下一轮召回）
```

`agent.conversation` 管理日常对话入口，`agent.harness` 管理任务规格与控制，
`agent.host` 管理真实运行生命周期，`agent.sessions` 负责持久化，
`agent.session_service` 负责查询、投影和命令分发。新增界面通过这些入口调用业务。
`desktop.workspace_manager` 保留 Qt 信号适配，核心 Host/Runtime 不导入 Qt 窗口。

`agent.execution` 是顺序协作引擎；`collaboration_sessions` 和 `collaboration_control`
管理协作会话。原有 Discussion 类名、事件名和历史 kind 值保留，避免改变存量记录和外部协议。

## 前端桥接

`ui/src/bridge/index.ts` 选择 Qt 或浏览器预览连接；`types.ts` 定义通信契约，
`parse.ts` 处理返回值，`client.ts` 包装 Qt 回调与订阅。
`mock.ts` 仅在没有 Qt WebChannel 的浏览器预览中动态加载，桌面入口不初始化示例数据。
页面继续从 `./bridge` 导入，管理后台继续使用独立 HTTP API。

## 验证

Python 回归测试用临时 PERSONAI_DATA_DIR，避免使用真实配置和聊天记录。
Qt 界面测试按模块分进程运行，避免 QApplication 被其他测试清理；
例如 `python -m unittest personai.test_conversation personai.test_agent_host` 用于无界面核心，
`python -m unittest personai.test_task_canvas_bridge` 单独验证 Qt 桥接。
前端在 `ui/` 执行 `npm test`、`npm run build`。
`tools/smoke_admin_*.py` 与 `tools/smoke_task_canvas.py` 提供真实 WebEngine 冒烟验证。

## 路径迁移表

仓库内 Python 导入、mock patch 目标、工具脚本与文档引用已一起迁移。
自定义外部脚本若引用旧模块，需要按此表更新；不保留第二套根目录转发模块。
用户数据目录 `.personai/` 中的路径没有变化。

| 旧源码路径 | 新源码路径 |
| --- | --- |
| `personai/admin_api.py` | `personai/admin/api.py` |
| `personai/admin_config.py` | `personai/admin/config.py` |
| `personai/admin_desktop.py` | `personai/admin/desktop.py` |
| `personai/admin_experience.py` | `personai/admin/experience.py` |
| `personai/admin_management.py` | `personai/admin/management.py` |
| `personai/admin_static.py` | `personai/admin/static.py` |
| `personai/admin_store.py` | `personai/admin/store.py` |
| `personai/admin_window.py` | `personai/admin/window.py` |
| `personai/memory.py` | `personai/memory/facts.py` |
| `personai/conversation_habits.py` | `personai/memory/habits.py` |
| `personai/conversation_memory.py` | `personai/memory/recall.py` |
| `personai/conversation_summary.py` | `personai/memory/summary.py` |
| `personai/memory_store.py` | `personai/memory/store.py` |
| `personai/memory_embeddings.py` | `personai/memory/embeddings.py` |
| `personai/window_pet.py` | `personai/desktop/pet_window.py` |
| `personai/chat_panel.py` | `personai/desktop/chat_panel.py` |
| `personai/desktop_chat.py` | `personai/desktop/conversation.py` |
| `personai/task_canvas_window.py` | `personai/desktop/task_window.py` |
| `personai/tray.py` | `personai/desktop/tray.py` |
| `personai/live2d_pet.py` | `personai/desktop/live2d_pet.py` |
| `personai/live2d_render.py` | `personai/desktop/live2d_render.py` |
| `personai/pet_sprite.py` | `personai/desktop/pet_sprite.py` |
| `personai/qt_runtime.py` | `personai/desktop/qt_runtime.py` |
| `personai/theme_presets.py` | `personai/desktop/theme_presets.py` |
| `personai/workspace_manager.py` | `personai/desktop/workspace_manager.py` |
| `personai/member_avatar.py` | `personai/desktop/member_avatar.py` |
| `personai/member_edit_dialog.py` | `personai/desktop/member_edit_dialog.py` |
| `personai/agent_host.py` | `personai/agent/host.py` |
| `personai/agent_runtime.py` | `personai/agent/runtime.py` |
| `personai/agent_sessions.py` | `personai/agent/sessions.py` |
| `personai/agent_session_service.py` | `personai/agent/session_service.py` |
| `personai/agent_harness.py` | `personai/agent/harness.py` |
| `personai/agent_targets.py` | `personai/agent/targets.py` |
| `personai/agent_collaboration.py` | `personai/agent/collaboration.py` |
| `personai/agent_discussion_control_service.py` | `personai/agent/collaboration_control.py` |
| `personai/discussion_sessions.py` | `personai/agent/collaboration_sessions.py` |
| `personai/collaboration_events.py` | `personai/agent/collaboration_events.py` |
| `personai/agent_evaluation.py` | `personai/agent/evaluation.py` |
| `personai/agent_auto_evaluation.py` | `personai/agent/auto_evaluation.py` |
| `personai/task_execution.py` | `personai/agent/execution.py` |
| `personai/task_contract.py` | `personai/agent/contract.py` |
| `personai/task_planning.py` | `personai/agent/planning.py` |
| `personai/tool_evidence.py` | `personai/agent/tool_evidence.py` |
| `personai/artifacts.py` | `personai/agent/artifacts.py` |
| `personai/runtime_controls.py` | `personai/agent/controls.py` |
| `personai/agent_api.py` | `personai/agent/api.py` |
| `personai/agent_api_commands.py` | `personai/agent/api_commands.py` |
| `personai/conversation.py` | `personai/agent/conversation.py` |
| `personai/runtimes/chat_api.py` | `personai/agent/runtimes/chat_api.py` |
| `personai/runtimes/__init__.py` | `personai/agent/runtimes/__init__.py` |
