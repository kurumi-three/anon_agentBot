# 0013：QQ 与 Gal 拆成可选的第一方插件

状态：第一阶段已实现（用户 2026-11-13 批准），分发方式（第 6 条）待定。日期：2026-11-13。核对代码基线：`e3c0ca4`；实现见“实现记录”。
来源：用户 2026-11-13 对照 DSH 的插件管理（安装、启用、停用、卸载分开）后要求：把功能分成内置和外置，QQ 连接和 Gal 先分出来。
与 [0001](0001-modular-monolith.md) 的关系：0001 冻结 A7，解冻要有真实需求并提交契约、资源归属和验证方案。本记录以用户的这项需求申请**部分解冻 A7**，只针对第一方可选插件；A6（界面扩展）与 A7b（第三方可执行插件）仍冻结。

## 问题

现在的形式：

| 功能 | 形式 | 能否单独去掉 |
| --- | --- | --- |
| 模型协议、后台记忆 | 内置服务插件 | 不需要 |
| QQ | 内置服务插件 `builtin.qq`，在 `services/plugin_host_service.py:64` 写死注册 | 设置里能开关，代码去不掉 |
| Gal | 不是插件：4 个工具在 `tools/registry.py:241` 随默认工具表注册 | 去不掉 |
| MCP 工具 | 插件市场的工具插件（子进程） | 能安装、启用、停用、卸载 |

2026-11-13 只读调查了“把 QQ 或 Gal 的代码从磁盘删掉会怎样”。结论是**核心会坏**，坏的不只是这两个功能：

| 删掉 | 后果 | 位置 |
| --- | --- | --- |
| QQ | 程序启动失败：插件服务在模块顶层导入 QQ 插件，而模型服务也要经过它 | `services/plugin_host_service.py:8`、`app.py:160`、`services/model_access.py:17` |
| QQ | **所有会话**（含桌面、桌宠、任务）的每次工具调用都被拒绝：0010 的执行时规则按模块名加载，加载失败时一律拒绝 | `tools/policy_engine.py:267` |
| QQ | Web 后台与本机 API 起不来：管理接口无条件导入 QQ 表情路由 | `admin/api.py:212` |
| QQ | 诊断页崩溃（前端直接读 `data.qq.error`）；QQ 设置页 500；lint 失败（import-linter 的忽略项指向已删模块） | `ui/src/admin/ResourcePages.tsx:92`、`admin/config.py:219`、`pyproject.toml:156` |
| Gal | 每个带工具的轮次都失败：默认工具表无条件导入 `automation.tools` | `tools/registry.py:241` |
| Gal | 屏幕感知的 OCR 兜底失效：它借用 `automation.ocr_service` | `services/vision_watcher_service.py:163` |
| Gal | lint 失败：分层契约把 `personai.automation` 列为源模块 | `pyproject.toml:98` |

所以“外置”的第一步不是打包，而是让核心在这两个插件**不存在**时照常工作，并且安全规则不因插件缺席而放松。

## 决定

### 1. 三类扩展

| 类别 | 是谁的代码 | 运行位置 | 管理方式 | 例子 |
| --- | --- | --- | --- | --- |
| 内置 | 本项目，核心的一部分 | 进程内 | 不能卸载 | 模型协议、记忆、会话与宿主、权限、桌宠、文件工具、通用 OCR |
| 第一方可选插件（本记录） | 本项目发布、受信任 | 进程内 | 启用、停用；分发方式见第 6 条 | QQ、Gal |
| 第三方 | 他人 | 子进程 | 插件市场 | MCP 工具（已有）；可执行服务插件（A7b，仍冻结） |

第一方可选插件与现在的内置服务插件一样在进程内运行，所以只加载核心里**登记过 ID 的第一方插件**；往目录里放一份代码不会被执行。社区那种“任何人写的插件直接加载”属于 A7b，要等 [0008](0008-windows-sandboxed-plugin-execution.md) 的隔离后端通过开放执行验收。

### 2. 核心保留“QQ 的数据格式”，移走“与 QQ 打交道的代码”

卸载后，QQ 产生的会话、记忆、事实、学习记录、用量记录仍在核心的库里，桌宠空间仍能查看。核心里这些按数据判断的逻辑**不移走**，因为它们负责卸载后继续隔离好友与群的数据，而且本来就不导入 QQ 模块：

- `agent/session_identity.py`（`qq:` 工作区决定记忆与事实作用域）、`channels/route_manager.py` 的 `scoped_conversation_profile`（群会话强制受限）、`agent/learning_policy.py`、`memory/recall.py` 的群判断、`learning/store.py` 的渠道名、`tools/capabilities.py` 的 `qq.read` / `qq.send`、`security/execution.py` 的 `spec_confirms_owner`。

移到插件里的是连接、收发、路由、设置读写、工具实现、提示词里的 QQ 段落和设置页的 QQ 部分。

这意味着核心仍“认识” QQ 的数据格式，不能说核心与 QQ 已完全无关；这样做的代价最小，也不会在卸载时丢掉隔离。

### 3. 插件通过上下文登记，停用时全部撤回

`PluginContext` 现在只有 `require / own / provide / subscribe / publish`。增加两类登记，停用时与现有资源一起撤回：

| 登记 | 取代的写死位置 | 停用后 |
| --- | --- | --- |
| 工具（带完整的能力声明、是否不可信输出、被注入污染后是否升格确认） | `tools/registry.py:241`；`security/injection.py` 按名字维护的两份名单对插件工具不再适用 | 从默认工具表移除；已装进某一轮的旧工具对象在执行前检查所属插件仍在启用中，否则拒绝 |
| 渠道：装配器、执行时拒绝规则、提示词段落、确认入口的逐会话例外 | `turn_assembly.BUILTIN_ASSEMBLERS`、`policy_engine.BUILTIN_CHANNEL_RULES`、`prompts/prompt_builder.py` 的 QQ 段落、`conversation_channel._accepts_confirmation` | 该渠道的会话不能开新轮次、所有工具调用被拒绝、不接受确认 |

关键的安全规则是第 2 行：**按渠道失败即拒绝，而不是全局失败即拒绝**。

- 会话属于哪个渠道，只看宿主记录（保存的 `conversation.channel` 与工作区前缀），与今天 0010 的判定相同。
- 属于某个插件渠道的会话，若该渠道的规则没有登记（插件停用、卸载或加载失败），这个会话的所有工具调用都拒绝。
- 桌面、桌宠、任务会话不询问插件规则，所以 QQ 缺席不再拖累它们。

这与 [0011](0011-tool-guards.md) 第 2 条一致：缺席的结果是更严，而不是放行。

插件能**缩小**但不能**扩大**核心的判定：

- 0012 的 shell 例外仍由核心先按记录确定候选（主人私聊根会话、保存的渠道与发送方），插件只回答“当前是否完整档”。插件不在时一律拒绝。
- 确认入口同理：共享的 QQ 渠道策略仍不接受确认，插件只能为核心认定的主人私聊打开例外。

### 4. 生命周期

| 操作 | 含义 |
| --- | --- |
| 启用 | 调用插件的 `start(context)`，插件登记服务、渠道、工具与清理函数 |
| 停用 | 撤回全部登记；取消该插件渠道里仍在运行的轮次（QQ 沿用 0012 的撤权：审批作废、进程树结束、清绑定）；连接、计时器等由已登记的清理函数释放 |
| 卸载 | 停用后移除代码与插件自己的设置文件；用户数据默认保留，另提供“同时删除数据”，删除前列出将删除的内容 |

Python 不能真正卸载已导入的模块：停用立即生效；代码删除在下次启动后才完全离开进程。

QQ 的“启用”就是现在 QQ 设置里的开关，管理页的插件列表与 QQ 设置页改的是同一个值。

### 5. Gal 的范围与先要留在核心的部分

- 插件 `builtin.gal` 包含 4 个工具（`detect_game_state`、`ocr_extract_text`、`click_game_window`、`send_game_key`）、游戏状态识别、窗口与截图、输入发送、安全检查，以及 `tools/auto_play_galgame.py` 用到的 `player` 与 `gal_commentary_agent`。
- **留在核心**：`automation/ocr_service.py` 与 `OCRResult` 移到 `perception/`，因为屏幕感知的 OCR 兜底要用。
- `tools.uiAutomation` 的配置仍在核心（权限页显示、`set_capability` 可开关）。Gal 未启用时，这两处不再列出这个开关。（第一阶段只做到 Gal 关闭时 `set_capability` 拒绝开启；Gal 未安装时两处都不列出，见 [0014](0014-official-plugin-packages.md)“评审修复”。）
- 停用 Gal 后，4 个工具都不再出现。今天两个只读工具不受任何开关控制，这是一个行为变化，默认保持启用。

### 6. 分发方式（待评审，第一阶段不依赖它）

| 方案 | 安装 / 卸载 | 代价 |
| --- | --- | --- |
| A. 构建时选择 | 打包时按功能选（`PERSONAI_BUILD_FEATURES` 已有 `qq`、`automation`）；运行时只有启用、停用和“删除数据” | 最小；运行时不能单独下载安装 |
| B. 运行时安装官方插件包 | 像 DSH 一样在管理页安装、卸载；包从本项目发布处下载，按随程序发布的摘要清单核对后解压到数据目录再导入 | 进程内代码，必须核对摘要；插件的依赖（`websockets`、`rapidocr` 等）要么随主程序带，要么一并安装 |

建议先完成第一阶段（第 7 条），再在 A 与 B 之间选。B 才是 DSH 那种单独安装和删除。

### 7. 第一阶段的顺序（每步单独提交）

1. OCR 服务移到 `perception/`，屏幕感知与 Gal 都从核心取用。
2. `PluginContext` 增加工具与渠道登记，渠道规则改为“按渠道失败即拒绝”；QQ 与 Gal 暂时仍从原位置登记，行为不变。
3. Gal 改成插件 `builtin.gal`，核心不再导入 `automation`。
4. QQ 改成可选插件，核心不再导入 QQ 模块；插件服务的 `restart_qq`、`qq_status` 等改成按插件 ID 的通用操作；管理页的 QQ 部分在插件未启用时隐藏。
5. 第一阶段验收（下节）。

界面代码（QQ 表情库等 React 组件）第一阶段仍随前端一起构建，只在插件启用时显示。真正由插件提供界面属于 A6，不在本记录。

## 验收方法

| 项目 | 验收 | 反向对照 |
| --- | --- | --- |
| 核心可独立运行 | 在测试进程里让 QQ 与 Gal 的包无法导入：应用装配、Web 后台、诊断页、桌面带工具的轮次、屏幕感知 OCR、lint 都正常 | 恢复任一处写死导入，测试失败 |
| 按渠道失败即拒绝 | QQ 插件缺席时，已有 QQ 会话的所有工具调用被拒绝、不能开新轮次；桌面会话不受影响 | 改成“缺席即放行”或“缺席全局拒绝”，各有用例失败 |
| 插件只能缩小判定 | 插件对非 QQ 会话回答“完整档”，shell 与确认仍被拒绝 | 改成直接采信插件回答，测试失败 |
| 停用撤回 | 停用后工具不在默认表中；已装进某一轮的旧工具对象执行前被拒；QQ 停用沿用 0012 撤权的三个时点 | 停用时不撤回工具，测试失败 |
| 启用后行为不变 | QQ、Gal 启用时装配快照与现在全等，0010、0012 与执行时加固的测试全部通过 | — |
| 数据保留 | 卸载后 QQ 会话、记忆、学习记录仍可在桌宠空间查看，群与好友的隔离不变 | — |

## 实现记录（2026-11-13，第一阶段）

| 步骤 | 提交 | 内容 |
| --- | --- | --- |
| 1 | `531e39f`、`119e4b9` | OCR 服务与 `OCRResult` 移到 `perception/ocr_service.py`；Gal 直接从那里导入，不留旧路径转发 |
| 2a | `11ae866` | `channels/plugin_channels.py` 取代 `policy_engine.BUILTIN_CHANNEL_RULES`：会话属于哪个插件渠道只看宿主记录；只有插件渠道的会话询问规则；规则缺席、抛异常或返回非字符串时只拒绝该渠道的会话。0012 的 shell 例外与 QQ 确认改为核心先按记录认定候选（`owner_candidate`），插件只能缩小 |
| 2b | `e0f2a7e` | `tools.registry.contribute_tools` 与 `PluginContext.contribute_tools / contribute_channel`：插件运行时登记，停用或启动失败时撤回；插件贡献的工具对象按弱引用记录，插件停用后仍握在某一轮里的旧对象在 `PolicyEngine.evaluate` 被拒（`plugin-stopped`） |
| 3 | `0030d82` | Gal 成为插件 `builtin.gal`，开关 `plugins.gal.enabled`（只认明确的 false，默认开启）；核心不再导入 `personai.automation`；关闭时 `set_capability` 不能开启界面自动化 |
| 4 | 本批 | QQ 成为可选插件：插件服务按名字加载 QQ 插件，缺失时登记一个永不启用的占位并在诊断里标“未安装”；QQ 的渠道规则改在插件启动时登记，插件未运行（停用、启动失败、未安装）时 QQ 会话的工具调用一律被拒、不能回答确认；管理接口的表情路由、QQ 设置页、上传限额、好友提示词、记忆的主人命名空间都在 QQ 缺失时降级；诊断页新增“可选插件” |

与提议的出入：

- QQ 的装配器仍按模块名加载（`turn_assembly.BUILTIN_ASSEMBLERS`），QQ 代码缺失时 QQ 轮次报错、不回落到默认装配。轮次只会从 QQ 渠道进入，而渠道本身随插件消失，所以没有改成登记式。
- 好友与群的提示词段落仍在核心的 `prompt_builder`（随旧 QQ 会话的数据格式一起保留，第 2 条）；只把读取 QQ 设置的那一处改为缺失时降级。
- 管理页的 QQ 部分在未安装时由接口返回“插件未安装”，导航入口仍在；按插件隐藏导航属于 A6。
- `plugins.gal.enabled` 放在“工具权限”页，没有单独的插件列表页；诊断页列出两个可选插件的安装与运行状态。

验证（2026-11-13，本地）：

- 本地 `tests/test_core_without_optional_plugins.py` 5 例，每例在新进程里让全部 QQ 模块与 `personai.automation` 无法导入，再跑真实核心：插件服务装配、记忆插件照常启动、诊断报告“未安装”；管理接口与诊断页 200、QQ 设置页 422、表情路由 404；默认工具表无 Gal 工具，桌面会话工具照常执行，旧的 QQ 私聊与群会话工具调用被拒、shell 来源被拒；QQ 轮次装配报错；好友提示词与主人命名空间降级。在内存中改回 6 处写死依赖（插件服务顶层导入 QQ、管理接口无保护导入表情路由、插件缺席时放行 QQ 会话、工具表重新导入 automation、主人命名空间无保护导入、QQ 设置页缺失时 500），全部被发现。
- `tests/test_plugin_contributions.py` 10 例、`tests/test_gal_plugin.py` 7 例；`tests/test_qq_execution_guard.py` 改为按渠道失败即拒的用例（缺席时 QQ 会话被拒而桌面、桌宠、任务不受影响；规则异常只拒 QQ；插件对好友、群、子会话回答“完整”无效）。依赖完整工具表或 QQ 渠道的既有测试改为像应用一样启动 `builtin.gal` 或登记 QQ 渠道（`tests/plugin_support.py`）。
- 装配快照全等（Gal 启用时模型看到的工具表不变）。全量回归、`tools/check.py`（导入环 15）、前端测试与构建、文档构建见提交说明。

未做：分发方式（第 6 条）——运行时安装另立 [0014](0014-official-plugin-packages.md) 提议；QQ、Gal 的真机验证（停用 Gal 后工具消失、停用 QQ 后旧会话被拒）。

## 调查中发现的问题（不属于本记录，建议单独处理）

2026-11-14 逐条核对后处理（单独提交），处理结果写在每条后面：

- `prompts/prompt_builder.py:233` 在 `try` 之外导入 QQ 设置；QQ 模块不可用时好友轮次会失败（第一阶段搬迁时自然消失）。——已在第一阶段消失：现在从运行中的 QQ 渠道取名单，未运行时按“没有工具”降级。
- `detect_game_state` 的输出含 OCR 文字和屏幕摘要，却不在不可信名单里，不会被包起来做注入检查。——已修：加入 `UNTRUSTED_TOOLS`（输出包进不可信块并做注入扫描）与 `SENSITIVE_TOOLS`（本轮读到注入后升格为必须确认），与 `ocr_extract_text` 一致。
- 两个“只读”工具截图前默认把游戏窗口切到前台（`automation/screen_capture.py` 的 `bring_to_front=True`），会抢走焦点，与“没有系统副作用”的说明不符。——已修：两个只读工具改用 `capture_window_read_only`，目标已在前台时抓屏幕区域，不在前台时用 PrintWindow 抓窗口缓冲（区域按位图比例裁剪）；两条都不行时报错请用户自己切到前台，不再替用户切换。自动游玩脚本本来就要点击该窗口，保留切前台。限制：DirectX 游戏在后台时 PrintWindow 常是黑屏，此时 OCR 读不到字，需用户把游戏放到前台。
- `automation/ocr_service.py` 的单例与缓存没有加锁，屏幕感知线程和对话线程可能同时使用。——已修：单例创建、模型加载各加锁，只加载一次；推理串行（引擎实例不保证可重入，单次推理已限 2 个 CPU 线程）；缓存读写加锁并返回副本。
- `tools/auto_play_galgame.py:40` 仍导入已改名的 `perception.anti_cheat`，脚本目前就跑不起来。——已修：`--list` 改按用户的“截图排除应用”（`privacy.excludedProcesses`）标出 BLOCK，与截图工具同一条规则；内置反作弊游戏名单已在 2026-10-29 移除，不恢复。

## 备选

- **只做构建时选择，不拆代码**：否决。删掉代码时核心会坏（见“问题”），构建时去掉功能也会遇到同样的导入。
- **一切皆插件的微内核**：不采用，理由同 0001。只拆这两个有具体需求的功能。
- **把 QQ 的数据判断也移进插件**：不采用。卸载后核心库里的 QQ 会话与记忆仍需隔离，插件不在就没人判断。
- **插件缺席时放行该渠道的工具**：否决。卸载 QQ 不能让旧的 QQ 会话拿到更多能力。
- **插件缺席时全局拒绝（现状）**：否决。卸载一个渠道不应让桌宠什么工具都用不了。

## 后果

- QQ 与 Gal 可以按插件启用、停用；第二阶段选定分发方式后可以单独安装与卸载。
- 核心仍保留 QQ 的数据格式知识与 `tools.uiAutomation` 配置，这是有意保留的依赖，不是遗漏。
- 新增的登记接口只开放给登记过 ID 的第一方插件；第三方仍走 MCP，可执行服务插件仍等 A7b。
- 管理页要区分“内置”“官方插件”“第三方插件”三组。

## 证据

| 层级 | 记录 |
| --- | --- |
| CI 契约证据 | 无 |
| 本地验证记录 | 第一阶段实现与验证见“实现记录”。设计阶段：2026-11-13 在 `e3c0ca4` 上只读调查 QQ 与 Gal 在核心中的全部引用（含 `ui/src` 与本地测试），关键位置逐一复核：`app.py:160`、`services/model_access.py:17`、`services/plugin_host_service.py:8`、`tools/policy_engine.py:267`、`admin/api.py:212`、`prompts/prompt_builder.py:233`、`tools/registry.py:241`、`services/vision_watcher_service.py:163`、`pyproject.toml:98` |
| 真机验收 | 不适用 |

相关：[0001 模块化单体与扩展边界](0001-modular-monolith.md)、[0008 Windows 受限进程执行后端](0008-windows-sandboxed-plugin-execution.md)、[0010 主人 QQ 私聊的工具范围](0010-owner-qq-tool-surface.md)、[0011 工具执行前的拒绝型守卫](0011-tool-guards.md)、[0012 主人 QQ 私聊的完整权限档](0012-owner-qq-full-access.md)、[实施档案](../architecture-next-steps.md)。
