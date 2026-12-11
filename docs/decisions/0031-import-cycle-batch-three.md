# 0031 第三批：拆开两个 10 模块导入循环

已实施并完成本地验证。初稿 2026-12-09，同日按评审修订，2026-12-10 完成 A、B 实施并收紧检查上限。延续 [0030 第 1 节](0030-host-managed-plugin-and-rust-boundaries.md)。

## 背景

`tools/check.py` 报告 `10 modules (ceiling 10)`。用 `.venv` 实测，所有强连通分量大小为 10、10、9、8、5、2、2、2。Grimp 把函数内导入也算作边，所以改成延迟导入不能断环。

- 分量一（工具策略核心加 agent 核心）：`agent.artifacts`、`agent.file_permissions`、`agent.sessions`、`agent.tool_context`、`attachments.store`、`security.execution`、`tools.approval`、`tools.file_sandbox`、`tools.policy`、`tools.policy_engine`。
- 分量二（agent 编排）：`agent.host`、`agent.conversation`、`agent.context_service`、`agent.compaction`、`agent.memory_service`、`agent.runtime`、`agent.runtime_turn`、`agent.runtimes.chat_api`、`agent.runtimes.codex_cli`、`agent.subagents`。
- 分量三（9 个，本批不处理）：`tools.registry`、`plugins.manager`、`plugins.pack_loader`、`prompts.prompt_builder`、`prompts.assistant_identity`、`memory.recall`、`tools.builtin`、`tools.learn_skill`、`tools.schedule`。

只做 A，上限仍是 10。A、B 都做完，上限才能收紧到 9。

## A. 工具策略核心

要断开的边及其引用：

| 边 | 引用 |
| --- | --- |
| `agent.artifacts → tools.policy` | `PathSandboxError`、`load_tools_config`、`resolve_in_workspace` |
| `agent.file_permissions → tools.policy` | `load_tools_config`、`validate_workspace_root` |
| `agent.tool_context → tools.file_sandbox` | `fingerprint` |
| `security.execution → tools.policy` | `_locate_workspace_path`（242 行）、`load_tools_config`（307 行） |

`policy.load_tools_config()` 末尾（150 行）在 `cfg is None` 时调用 `file_sandbox.apply()`，把配置绑定到当前会话并收窄写范围（[0022](0022-capability-interface.md)）。原样搬走会把回边一起带走，删掉则会让会话内工具失去绑定。

1. 新建 `personai/tools/tool_config.py`，只依赖 `config`、`security.paths`、`common.log`。放入 `ToolsConfig`、`PathSandboxError`、`validate_workspace_root`、`_match_any`、`workspace_roots`、`_locate_workspace_path`，以及纯解析函数 `load_raw_tools_config()`（即现在的 `load_tools_config` 去掉末尾 `apply`）。
2. `policy.load_tools_config()` 留在原处，改为 `load_raw_tools_config()` 再 `apply()`，行为不变。`policy` 再导出上述名字。
3. `file_permissions` 与 `artifacts` 改用 `tool_config.load_raw_tools_config()`（`artifacts` 继续保留 `load_tools_config` 别名以兼容现有调用方与测试补丁）；`security.execution` 改用 `tool_config._locate_workspace_path` 与 `apply(load_raw_tools_config())`，保留会话绑定。
4. `artifacts.receipt_for_written_file` / `receipts_for_written_files` 在不传 `config` 时通过 `tool_context.optional_current()` 与 `file_permissions.tools_config()` 绑定当前会话工作区；`tools.learn_skill` 与 `tools.schedule` 改经 `file_sandbox.receipt_for_written_file` 入口，顺带移除两条 `tools → agent.artifacts` 直接依赖及 `pyproject.toml` 对应豁免。
5. 新建 `personai/tools/call_fingerprint.py`，放入 `RESERVED` 与 `fingerprint`，只依赖标准库。`file_sandbox` 再导出。
6. `safe_local_path` 增加参数 `resolve_fn`。工具回合内的调用方（`tools.documents.save_document`、`tools.file_sandbox.import_paths`）显式传 `resolve_in_workspace`。宿主侧调用方（`artifacts` 内部核验与打开、`agent.file_changes`）的默认值，要先核实宿主线程上 `execution.resolve_path` 是否等价于 `_locate_workspace_path(apply(config))` 且 `apply` 在会话外无副作用：等价则默认 `_locate_workspace_path`，不等价则由调用方注入，保持现有解析结果。

`execution → file_sandbox`（243 行，`ApplicationBackend.resolve_path` 调 `apply`）两端都在工具策略核心内，本批保留。分量一预计拆成工具策略核心与 agent 核心两个小环，实际大小以实测为准。

## B. agent 编排

1. `RuntimeRequest.prepare_context` 在 `context_builder` 为空时不再兜底导入 `ContextService`（`runtime.py`），改为直接抛出 `AgentRuntimeError`。`personai` 中仅 `host.py` 构造 `RuntimeRequest` 并始终传入 `context_builder`；依赖兜底的本地测试改为显式传入。
2. 把 `conversation.py` 中的 `DEFAULT_HISTORY_MAX_MESSAGES`、`history_limit`、`tail_history`、`is_group_profile` 移到仅依赖 `personai.config` 的 `personai/agent/history_window.py`，`conversation` 保留包装与再导出（兼容针对 `conversation.load_app_config` 的补丁）。`context_service`、`compaction`、`memory_service` 与 `host` 均改从 `history_window` 导入。

实测结果：分量一（10）拆成 `5`（`security.execution`、`tools.approval`、`tools.file_sandbox`、`tools.policy`、`tools.policy_engine`）与 `3`（`agent.file_permissions`、`agent.sessions`、`attachments.store`），`agent.artifacts` 与 `agent.tool_context` 完全脱环；分量二（10）彻底清零。全部多模块强连通分量从 `10, 10, 9, 8, 5, 2, 2, 2` 降为 `9, 8, 5, 5, 3, 2, 2, 2`。

## 约束

- 删除某条 `tools → agent` 导入后，同步删除 `pyproject.toml` 里对应的 `ignore_imports` 行（`unmatched_ignore_imports_alerting = "error"`）。
- 不新增开关，不改用户可见行为。

## 验收与实测记录（2026-12-10）

- `tools/check.py` 全项通过：`ruff`、`import-linter`（3/3 合约保留，并从 `pyproject.toml` 删掉 `tools.learn_skill -> agent.artifacts` 与 `tools.schedule -> agent.artifacts` 两条豁免，剩余 10 条）、`official-plugins`、`model-prices`、`system access`（0 条豁免），最大导入环实测 `9 modules (ceiling 9)`，`tools/check.py` 的 `MAX_CYCLE_MODULES` 已收紧至 `9`。
- `tests/ci` 全部 52 项通过（含新增的 `RuntimeRequest.prepare_context` 契约、`history_window` 与 `conversation` 兼容导出、`tool_config`/`call_fingerprint` 再导出及 `tool_context` 会话回执绑定单测）。
- 本地重点回归（隔离临时 `PERSONAI_DATA_DIR`）：工作区权限与读写（`test_file_permissions`、`test_file_edit`、`test_read_anywhere`、`test_capability_boundaries`、`test_capability_rules`）、产物核验与回执（`test_artifacts`、`test_artifact_receipts`、`test_thinking_and_widgets`）、撤销 diff（`test_turn_file_changes`）、学习资料导入与工具（`test_study_ingest`、`test_study_ingest_core`、`test_study_plugin`、`test_tools_learn_skill`、`test_tools_schedule`、`test_tools_policy`、`test_tool_evidence`）、运行时与恢复（`test_chat_api_runtime`、`test_codex_cli_runtime`、`test_tools_runtime`、`test_model_fallback`、`test_qq_groups`、`test_reasoning_preferences`、`test_subagent_delegation`、`test_startup_continuation`、`test_startup_recovery`、`test_runtime_turn`、`test_agent_harness`、`test_agent_runtime`、`test_task_execution`）、上下文压缩与对话历史（`test_context_compaction`、`test_conversation`、`test_conversation_memory`、`test_chat_panel_speech`）均通过。

## 撤回

删除三个新模块，恢复原定义位置，上限回到 10。原模块一直再导出这些名字，所以外部调用方不受影响。
