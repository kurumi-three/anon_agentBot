# PersonAI 插件市场与本地插件

插件给同一个桌宠增加工具，由现有 Harness 管理调用、确认和执行记录。插件不创建新角色，不修改桌宠人设。已有知识包继续提供知识和步骤，插件则提供可执行的工具。

此外，主程序已用独立的 [服务插件宿主](service-plugins.md) 管理 QQ 的内置服务生命周期。该入口暂不安装第三方服务插件；本页仍介绍 MCP 工具插件。

## 快速试用

1. 重启 PersonAI，从托盘打开「Web 管理后台 → 插件市场」。
2. 在「发现插件」找到「文本小助手（示例）」，点击「安装」。安装完成时仍为关闭状态。
3. 切到「已安装」，点击「启用」，核对权限说明和 Python 解释器，点击「信任并启用」。
4. 阅读本地程序运行提示后确认。首次启用会启动 MCP 检查，成功后显示 `text_stats` 工具；检查完成即关闭子进程。
5. 在普通桌宠聊天或桌宠空间任务中说：「用文本小助手统计这段文字的字符数和行数：你好，PersonAI。」
6. 默认每次调用需要确认。已安装卡片的“信任策略”可改为只读自动允许或全部自动允许，保存后持久生效。调用结果进入原工具循环，Harness 会话继续记录工具证据。
7. 点「停用」可禁止新调用并停止在途进程。等操作结束后可「卸载」。安装、启用和卸载会显示异步操作的实际结果；离开页面再回来可继续查看未结束操作。

工具总开关关闭、当前模型不支持工具调用，或模型没有选择该工具时，不会执行插件。示例本身不调用模型、不联网、不读取用户文件；让桌宠决定调用仍会使用原有聊天模型。

开发环境默认使用启动 PersonAI 的 Python。打包版必须选择一个单独安装的 Python 解释器，例如插件专用 venv 中的 Python；不能填写 `PersonAI.exe`。宿主不会运行安装脚本、自动安装 Python 或执行 pip/npm。缺少第三方依赖时，需要用户在所选解释器环境中自行配置；自带文本示例只用标准库。

## 兼容范围与 MCP 能力

- **本地插件包**（文件夹或 ZIP，根目录含 `plugin.json`）：`schemaVersion=1`，支持 `python-stdio`、`command-stdio`（外部命令型，见 [docs/command-plugins.md](command-plugins.md)）和 `http`（远程 Streamable HTTP / SSE）。
- **标准 `mcpServers` JSON 导入**：在「设置 → 插件 → 导入 MCP JSON」中可直接粘贴 Claude Desktop / Cursor / Cherry Studio / VS Code 通用的 `mcpServers`（或 `servers`）JSON，自动生成校验后的 `plugin.json` 并默认以停用状态安装，用户确认信任后方可启用。
- **MCP 协议版本**：兼容 `2024-11-05`、`2025-03-26`、`2025-06-18` 工具协议握手，支持 `initialize`、`notifications/initialized`、`tools/list`（含分页）与 `tools/call`。结果支持 `text`、内嵌文本 `resource` 及 `image`/`audio` 安全占位描述。
- **长连接复用（`keepAlive`）**：可信模式下的 `python-stdio` / `command-stdio` 插件可声明 `"keepAlive": true`（通过 `mcpServers` 导入的命令型服务默认开启），在同一世代内复用已握手的子进程以降低冷启延迟并支持有状态 MCP 服务；超时、取消、停用、卸载、退出或闲置超过 5 分钟时自动终止回收。受限沙箱模式（`sandboxed`）始终保持单次隔离短会话。
- **远程 HTTP / SSE MCP**：`runtime.kind = "http"` 仅允许 `https://` 或显式本机开发地址（`http://127.0.0.1` / `localhost` / `[::1]`），禁止跨源重定向与 SSE 跨源 endpoint，请求头值在管理后台列表投影中自动脱敏。
- 不支持服务端反向请求（sampling / roots）、自动更新或前端界面代码注入；每次工具调用仍需宿主显式授权。

## 市场目录与插件源

市场参考 MaiBot 的发现/已安装分区、搜索分类与兼容性提示，以及 Nekro Agent 的目录/详情/安装流程。当前默认提供随程序打包的文本工具，未接入一个已有的公共 PersonAI 社区服务器，也不显示虚构的下载量或评分。MaiBot 和 Nekro Agent 的原生插件需要适配 PersonAI 协议后才能安装。

点击「插件源」填写 HTTPS JSON 目录地址，再点击「刷新目录」。浏览只读取本地缓存，程序启动不会联网刷新目录；刷新失败会保留上次成功的列表。清空源地址可恢复内置目录。搜索支持名称、ID、用途，分类和兼容性可筛选；详情显示版本、作者、权限和内容校验值。符合目录的已安装插件可在插件卡片直接一键原地更新。

目录结构示例（`sha256` 必须替换为实际 ZIP 文件的 64 位小写 SHA-256）：

```json
{
  "schemaVersion": 1,
  "plugins": [{
    "id": "my-tool",
    "name": "我的工具",
    "version": "1.0.0",
    "description": "工具的用途",
    "author": "作者",
    "category": "效率工具",
    "format": "personai-python-stdio-v1",
    "permissions": ["仅处理明确传入的文本"],
    "homepage": "https://example.org/my-tool",
    "downloadUrl": "https://example.org/my-tool-1.0.0.zip",
    "sha256": "0000000000000000000000000000000000000000000000000000000000000000"
  }]
}
```

目录最大 1 MB、200 项。下载仅支持 HTTPS（含重定向），不携带后台登录令牌；安装前校验 ZIP 摘要、包内 ID/版本/权限与目录是否一致，再复用原有路径、大小和链接检查。校验只证明与所选目录一致，不证明插件可信。下载和安装本身不运行代码，启用仍需要确认信任。目录及缓存保存在 `.personai/plugins/marketplace.json`。

## 插件信任策略

已安装插件卡片显示当前策略，“信任策略”弹窗提供三档设置。

| 策略 | 调用行为 |
| --- | --- |
| `ask` 每次确认 | 新安装、导入和旧记录的默认值，每个工具都需要确认 |
| `auto-read` 只读自动允许 | 仅 `readOnlyHint` 为布尔值 `true` 且 `destructiveHint` 不是 `true` 时自动允许，其余工具需要确认 |
| `auto-all` 全部自动允许 | 此插件的工具自动允许，包括写入或删除操作 |

工具详情显示插件声明的只读、破坏性、幂等与外部资源标注，以及当前策略下是否需要确认。宿主仅保留 `readOnlyHint`、`destructiveHint`、`idempotentHint`、`openWorldHint` 四个布尔标注，字段类型错误时拒绝发现工具。标注由插件提供，其可信度由用户在选择策略时判断。

策略存入 `.personai/plugins/state.json`，插件清单不能自行设置。修改策略会更换 `generation`、刷新工具表、取消在途操作并关闭复用连接。旧工具表、等待确认的调用与迟到的启用结果随之失效。已发生的外部操作需要核实。

旧记录缺少策略时读取为 `ask`，缺少工具标注时读取为空标注，下一次写入状态时保存迁移结果。如果当前服务返回旧缓存未记录的标注，首次调用会要求重新启用，以重新确认完整工具声明。

受管会话的进程隔离、网络限制、外部渠道访客限制和输出内容审查继续生效。自动放行只决定插件工具是否需要逐次确认，实际执行还要通过这些权限检查。

管理端通过 `POST /api/v1/admin/actions` 提交 `plugin.trust`，包含 `id`、`trustPolicy`、`confirmed: true`，并将插件列表记录的 `generation` 作为 `revision`。动作同步返回，版本冲突返回 HTTP 409。此接口独立于后续的插件配置功能。

## 包结构与清单

可参考仓库中的 `examples/plugins/text-utils/`：

```text
text-utils/
  plugin.json
  server.py
```

```json
{
  "schemaVersion": 1,
  "id": "text-utils",
  "name": "文本小助手",
  "version": "1.0.0",
  "description": "统计明确传入的文本",
  "runtime": {
    "kind": "python-stdio",
    "entry": "server.py"
  },
  "permissions": ["仅处理传入文本，不主动读文件或联网"]
}
```

ID 只接受小写字母开头、字母/数字/连字符，最多 24 字符。第一版拒绝未知清单字段，不能声明自动安装脚本、任意命令或继承宿主环境变量。`permissions` 是作者对用途的说明，不是系统强制执行的权限。

服务必须以 UTF-8 逐行 JSON-RPC 读写 stdin/stdout，日志不能写入 stdout。宿主通过参数数组启动解释器，不经过 shell，使用 `-I -B -u -X utf8`。Python 隔离模式不自动把插件目录加入模块搜索路径；多文件插件如需导入自带模块，应在入口中显式处理路径，第三方依赖来自所选解释器。示例代码展示无第三方依赖的最小服务。

默认每次调用建立短会话，依次初始化、核对 `tools/list`、执行 `tools/call` 并结束进程。信任模式下可通过 `keepAlive` 复用连接，每次调用仍会核对工具声明。持久数据应放在 `PERSONAI_PLUGIN_DATA_DIR`。

## 安装与数据

默认存储位于当前 PersonAI 数据目录：

```text
.personai/plugins/
  state.json              # 版本、包指纹、启用状态、信任策略、授权代次、工具及标注缓存、解释器、最近错误
  packages/<plugin-id>/    # 安装后的程序文件
  data/<plugin-id>/        # 独立插件数据，也是子进程工作目录
```

设置 `PERSONAI_DATA_DIR` 或使用便携版时，沿用项目现有数据目录规则。

安装在临时目录完成检查与复制，再移动到正式包目录并保存状态；状态保存失败会撤回本次复制。扫描/复制有大小及数量限制，不执行包内代码；拒绝路径穿越、绝对路径、Windows 设备名/附加流、大小写冲突、符号链接/联接/重解析点、加密 ZIP 和特殊文件。

本地安装遇到相同 ID 会提示升级或先卸载。卸载只清理管理目录中的程序包，保留 `data/<id>`、交付文件和用户资料。重装相同 ID 会继续使用保留的数据。

启用前和每次调用前核对已安装包的 SHA-256 指纹。包内容变化必须重新安装确认。启用成功缓存工具说明，重启和普通聊天获取工具表时不会启动插件。调用前工具名称、说明、参数 schema 或受支持标注与缓存不一致时拒绝执行，要求重新启用确认。此检查不能证明同样说明下的实现行为没有变化。

## 市场插件原地更新

通过 `POST /api/v1/admin/actions` 提交 `plugin.upgrade`。请求包含插件 `id`、`/resources/market` 返回的 `revision`、`/resources/plugins` 中已安装插件的 `generation` 和 `confirmed: true`。后台异步执行，通过 `/jobs/{id}` 查询结果。

下载和 SHA-256、清单校验完成后，该插件暂时退出工具表。宿主等待在途操作结束，回收长连接，保留旧包备份，再切换包目录与授权代次。提交失败时恢复旧包和状态。进程在切换中断后，下次读状态时按已提交指纹恢复对应的包。升级保留 `data/<id>`、`config/<id>.json` 和加密凭据文件。取消截止到开始切换包目录。通过初始化发生的插件数据写入或服务端操作按其自身语义保留。

已启用的插件在权限说明、运行时、配置清单和来源一致时会在暂存目录发现工具。工具名、说明、参数 Schema 和标注一致才恢复启用并沿用原信任策略。来源、运行方式、配置或工具发生变化时，新版保持停用等待复核。来源检查会核对目录来源和下载地址的 HTTPS 源站。原来停用的插件升级后继续停用。

作业结果包含 `previousVersion`、`version`、`generation`、`enabled`、`requiresConfirmation` 和 `changes`。其中 `changes.tools` 返回新增、移除和变更的工具名称，跳过发现时为 `null`；若内嵌 Skill 文档变化，`changes.skillsChanged` 为 `true` 并停留在停用状态等待复核。

## 声明式配置、内嵌 Skill 与开发模式（0029）

详细架构决策见 [0029 面向自动化的第三方插件体系升级](decisions/0029-plugin-automation-and-ecosystem.md)。

- **声明式配置（`configSchema`）**：插件可在 `plugin.json` 声明 `string` / `secret` / `boolean` / `number` / `select` 字段并绑定到环境变量（禁止系统保留变量）或 HTTP 请求头模板（`${key}`，不回退读取宿主 `os.environ`）。普通配置保存于 `.personai/plugins/config/<id>.json`，`secret` 字段复用 `ProviderSecretStore` 加密存储于 `.personai/plugins/plugin-secrets.json`，接口只返回是否已保存，永不回显明文；插件回显的密钥文本会在工具结果返回前自动脱敏。受限沙箱模式（`sandboxed`）下若存在必填 `secret` 会拒绝启动。
- **内嵌 Skill 文档（`skills` / `SKILL.md`）**：插件可在包根目录提供 `SKILL.md` 或在 `plugin.json` 声明相对路径 `skills` 列表（≤ 8 份，单份 ≤ 64 KiB），启用插件后自动挂载进知识包提示词加载链（`pack_loader.load_plugin_packs()`），停用或卸载即时生效。
- **开发模式链接与重载**：管理后台「本地安装」勾选「开发模式链接」调用 `plugin.link_dev`，直接指向本地源码目录而不复制进受管目录；修改代码后在已安装卡片点「重载」（`plugin.reload`）即可刷新指纹与工具声明并按原状态重启；「移除链接」只取消登记，不删除源码目录。仓库 `examples/packs/plugin-creator/` 提供轻量造插件知识包供参考。

## 授权与生命周期

后台启用会真实执行 Python 代码，包括初始化和发现工具，所以首次启用提示同时展示解释器、入口和包指纹。启用和发现不等于会话获准运行。当前应用层执行后端无法隔离任意插件进程：受管 Agent 会话会在实际启动前拒绝调用，人工确认也不能代替运行隔离。插件描述不能自行声明免审批、无文件访问或无网络访问来绕过此限制。后续系统或远程后端必须同时落实文件、网络与子进程边界后，才能开放受管调用。

子进程环境只保留少量系统运行变量及 `PERSONAI_PLUGIN_DATA_DIR`，不主动传递 API key、主配置路径、PYTHONPATH 或整个宿主环境。仍须只运行可信代码：插件具有当前 OS 用户权限，可以自行读文件、联网或运行程序；这不是针对不可信代码的系统沙箱。

### 两种运行模式（python-stdio）

宿主按 `app-config.json` 的 `tools.pluginIsolation` 决定 python-stdio 插件的运行方式，对全部插件统一生效。取舍见 [0008](decisions/0008-windows-sandboxed-plugin-execution.md)。

Windows 便携包自带受限运行时（`runtime\python-3.13.17\`，Python 官方 Embeddable 包，未改动），只需：

```json
{ "tools": { "pluginIsolation": "sandboxed" } }
```

源码运行或想换运行时，用 `tools.isolatedRuntime` 指定目录，它优先于内置运行时：

```json
{ "tools": { "pluginIsolation": "sandboxed", "isolatedRuntime": "D:\\path\\to\\python-runtime" } }
```

| | 信任模式（`trusted`，未设置时默认） | 受限模式（`sandboxed`） |
| --- | --- | --- |
| 解释器 | 启用时选择的 Python，可用其中的第三方库 | 配置目录中的 `python.exe`（建议官方 Embeddable 包），不加载第三方库 |
| 文件 | 当前用户能读写的都能读写 | 只读运行时目录与插件包目录；读不到 `.personai`、密钥和聊天记录 |
| 网络 | 不限制 | AppContainer 不给网络能力 |
| 数据目录 | 传入 `PERSONAI_PLUGIN_DATA_DIR`，作为工作目录 | 不传入；工作目录为运行时目录 |
| 失败时 | — | 沙箱建立失败即拒绝启动，不退回信任模式 |

- 受限模式目前只在 Windows 上实现（AppContainer＋Job Object）。其他平台配置后会拒绝启动 python-stdio 插件，并说明该平台暂不支持。
- 配置有误一律拒绝启动，不退回信任模式：`pluginIsolation` 取值不是 `trusted` 或 `sandboxed`；只设置了 `isolatedRuntime` 而没有设置 `pluginIsolation`；受限模式下运行时目录不存在、没有 `python.exe`，既没有配置运行时、当前版本也没有内置运行时，或当前平台没有沙箱后端。
- 内置运行时只解决“有没有运行时”，不替你选择模式：没有设置 `pluginIsolation` 时仍按信任模式运行。每次启动前按发布清单核对内置运行时的每个文件；文件被改动、多出或缺少时拒绝启动，需要重新解压便携包。不要往这个目录里放东西。
- 启用时记录运行模式；受限模式还记录运行时目录和运行时清单的指纹（文件相对路径、大小，以及 `._pth` 的内容）。调用时只要模式、目录或清单与启用时不同，就拒绝执行，需要停用后重新启用。这样切换配置不会让已授权的插件悄悄换一种方式运行。
- 0008 之前启用的插件记录里没有运行模式，按信任模式处理。
- 首次以受限模式启动时，宿主给运行时目录加一条只读授权，对象是 PersonAI 专用的固定能力 SID；之后每次启动只带上这个能力，不再改写运行时目录的权限，多个 PersonAI 同时运行也不会互相覆盖。这条授权在退出后保留，删除运行时目录即一并删除。运行时目录里不能有符号链接或目录联接，否则拒绝授权。
- command-stdio 插件不受此配置影响，始终按信任模式运行。
- 受管 Agent 会话仍然拒绝插件进程，两种模式都一样。是否在受限模式下放开受管调用，另行决定。
- 依赖第三方库或插件数据目录的插件不能在受限模式下运行。

插件工具有独立名称空间，不能覆盖内置工具。停用、重新启用或修改信任策略会更换授权代次；旧工具表或等待确认中的旧调用不能沿用授权。执行前再次检查工具总开关、启用状态和版本。

- 安装最多 16 个包；每包最多 256 个文件，单文件 2 MB，总计 10 MB。
- 每包最多 8 个工具，同时启用的插件工具最多 48 项。
- 全部插件最多 2 个并发操作，同一插件最多 1 个；繁忙时明确返回，不排无限队列。
- 启用检查超时 20 秒，调用超时 45 秒；不自动重试。
- 单条协议消息最多 256000 字节，工具参数最多 64000 字符，结果最多 32000 字符。
- 超时、任务取消、停用和正常退出会结束子进程。Windows 使用 Job Object，Linux 使用进程组清理普通子孙进程；它们只负责生命周期，不限制文件或网络访问，也不保证制止恶意脱离进程组的代码。
- 取消/超时不能撤销已经发生的外部操作，失败也不代表什么都没发生。插件输出的路径或自报成果不会被自动登记为可信交付文件。

未启用长连接的插件在空闲时只保留工具缓存。启用 `keepAlive` 的插件按前述规则复用并回收进程。插件自身的 CPU/内存仍取决于实现，第一版不提供 OS 级资源配额。

## 代码入口与验证

- `personai/plugins/package.py`：包检查、清单和指纹。
- `personai/plugins/stdio.py`：有超时及取消的 MCP tools 客户端、进程清理；`run_sandboxed` 为受限模式的启动路径。
- `personai/security/execution.py`、`personai/security/sandbox_windows.py`：跨平台受限进程接口与 Windows 后端。
- `personai/plugins/manager.py`：安装、启停、工具缓存、代次校验、卸载。
- Web 管理后台的“插件市场”页：后台处理安装与启动。
- `personai/tools/registry.py`：把插件工具纳入现有工具表。
- `personai/tools/loop.py`：按插件策略进入现有权限判断和证据写入，将取消信号传入可取消工具。
- `packaging/personai.spec`：随便携版包含只读示例。

测试使用临时目录、模拟模型和真实 Python 子进程，覆盖恶意 ZIP、安装失败回滚、状态损坏、显式信任、包修改、工具说明变化、旧授权失效、取消/停用/退出/超时、真实 Host 拒绝未隔离进程及 SQLite 证据，以及 Qt 按钮安装/启用/卸载和 GUI 响应。不访问真实模型或安装第三方依赖。当前实测环境为 Windows，Linux 进程组分支尚未实机验证。

相关执行契约见 [架构对照与演进](architecture-reference.md) 和 [会话权限](agent-harness-architecture.md#为会话选择文件权限)。
