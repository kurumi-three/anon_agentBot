# PersonAI 插件与 MCP

插件给同一个桌宠增加工具，由现有 Harness 管理调用、确认和执行记录。插件不创建新角色，不修改桌宠人设。已有知识包继续提供知识和步骤，插件则提供可执行的工具。

此外，主程序已用独立的 [服务插件宿主](service-plugins.md) 管理官方功能扩展与内置宿主服务生命周期。社区作者可通过 HTTP MCP 服务接收后台事件，并在现有插件卡片显示回执。

## 快速试用

1. 重启 PersonAI，从托盘打开「Web 管理后台 → 插件 → 插件与 MCP」。
2. 点击右上角「导入 MCP JSON」粘贴标准 `mcpServers` 配置，或点击「本地安装」选择 `examples/plugins/text-utils/` 示例目录。安装完成时默认停用。
3. 在「MCP 服务与社区插件」卡片点击「启用」，核对权限说明和运行环境，点击「信任并启用」。
4. 首次启用会启动 MCP 检查，成功后显示已发现的工具；短会话检查完成即关闭子进程。
5. 默认每次调用需要确认。插件卡片的“信任策略”可改为只读自动允许或全部自动允许，保存后持久生效。调用结果进入原工具循环，Harness 会话继续记录工具证据。
6. 点「停用」可禁止新调用并停止在途进程；点「删除」会自动停用并立即移除插件包（保留插件数据）。安装、启用和删除会显示异步操作的实际结果；离开页面再回来可继续查看未结束操作。
7. 切换到「插件清单（只读）」可查看所有 MCP 服务、官方功能扩展与折叠的内置核心宿主服务快照。

工具总开关关闭、当前模型不支持工具调用，或模型没有选择该工具时，不会执行插件。示例本身不调用模型、不联网、不读取用户文件；让桌宠决定调用仍会使用原有聊天模型。

开发环境默认使用启动 PersonAI 的 Python。打包版必须选择一个单独安装的 Python 解释器，例如插件专用 venv 中的 Python；不能填写 `PersonAI.exe`。宿主不会运行安装脚本、自动安装 Python 或执行 pip/npm。缺少第三方依赖时，需要用户在所选解释器环境中自行配置；自带文本示例只用标准库。

## 本地插件升级

在已安装插件上选择“本地升级”，输入新版文件夹或 ZIP 路径。预览会读取两个版本的清单和 Skill 文件，列出权限、事件订阅、运行参数、配置字段与 Skill 的变化。预览期间动态工具显示为待核验。

确认时宿主重新计算新包摘要并检查已安装插件的代次。任一变化都需要重新预览。提交成功后新版处于停用状态，点击“启用”核对权限并发现新版工具。开发链接继续使用“重载”。

## 兼容范围与 MCP 能力

- **本地插件包**（文件夹或 ZIP，根目录含 `plugin.json`）：`schemaVersion=1`，支持 `python-stdio`、`command-stdio`（外部命令型，见 [docs/command-plugins.md](command-plugins.md)）和 `http`（远程 Streamable HTTP / SSE）。
- **标准 `mcpServers` JSON 导入**：在「设置 → 插件 → 导入 MCP JSON」中可直接粘贴 Claude Desktop / Cursor / Cherry Studio / VS Code 通用的 `mcpServers`（或 `servers`）JSON，自动生成校验后的 `plugin.json` 并默认以停用状态安装，用户确认信任后方可启用。
- **MCP 协议版本**：兼容 `2024-11-05`、`2025-03-26`、`2025-06-18` 工具协议握手，支持 `initialize`、`notifications/initialized`、`tools/list`（含分页）与 `tools/call`。结果支持 `text`、内嵌文本 `resource` 及 `image`/`audio` 安全占位描述。
- **长连接复用（`keepAlive`）**：可信模式下的 `python-stdio` / `command-stdio` 插件可声明 `"keepAlive": true`（通过 `mcpServers` 导入的命令型服务默认开启），在同一世代内复用已握手的子进程以降低冷启延迟并支持有状态 MCP 服务；超时、取消、停用、卸载、退出或闲置超过 5 分钟时自动终止回收。受限沙箱模式（`sandboxed`）始终保持单次隔离短会话。
- **远程 HTTP / SSE MCP**：`runtime.kind = "http"` 仅允许 `https://` 或显式本机开发地址（`http://127.0.0.1` / `localhost` / `[::1]`），禁止跨源重定向与 SSE 跨源 endpoint，请求头值在管理后台列表投影中自动脱敏。
- 不支持服务端反向请求（sampling / roots）、自动更新或前端界面代码注入；每次工具调用仍需宿主显式授权。

## 社区设置页

在 `plugin.json` 添加 `"adminPage": {"label": "任务动态"}` 即可在「设置 → 扩展」看到页面。导航名称限 1 至 40 字。宿主按插件 ID 生成 `community-<id>` 路由，标题取自清单的 `name`。页面展示插件版本、启用状态、订阅和最近回执。声明了 `configSchema` 的插件可从此处编辑自身配置。

安装后即可打开页面并填写启用前所需的配置。停用后可以继续查看或编辑配置，卸载会撤回页面。升级前已安装的示例需要更新插件包或重新安装，开发链接可点「重载」读取新清单。

## 社区事件服务

以任务状态插件为例，在项目根目录运行 `python examples/plugins/task-status/server.py`，然后在「设置 → 插件与 MCP → 本地安装」填入 `examples/plugins/task-status` 的绝对路径。在启用对话框核对服务地址和订阅范围，确认后完成一次工作台 Agent 任务。插件卡片会显示“最近任务已完成”。停用后停止投递。服务进程由插件作者或部署者运行，在 Docker 中，示例的回环地址指向 PersonAI 容器所在的网络命名空间。独立部署可填写服务的 HTTPS 地址。

服务器更新包也附带该示例。在 Compose 部署目录用 `sudo docker compose exec --user personai personai python /app/examples/plugins/task-status/server.py` 前台试跑，然后在 Web 后台本地安装 `/app/examples/plugins/task-status`。按 Ctrl+C 结束示例服务。

插件包根目录的 `plugin.json` 新增可选字段 `"eventSubscriptions": ["agent.runtime.finished"]`，可同时订阅 `agent.runtime.started`。这两个事件仅供已启用的 HTTP 插件订阅。可用现有配置表单注入请求头凭据。启用时服务需在 MCP 握手中声明 `capabilities.tools = {}` 及 `capabilities.experimental["org.personai/events-v1"] = {}`，纯事件服务可为 `tools/list` 返回 `{"tools":[]}`。

每次投递使用 JSON-RPC 方法 `org.personai/events/handle`。参数为宿主生成的 `id`、`timestamp`、`type`，结束事件另带 `status`，其值为 `completed`、`failed`、`cancelled` 或 `interrupted`。服务返回 `{"statusText":"最近任务已完成"}` 作为 JSON-RPC result，文字上限 160 字，由宿主按纯文本渲染。事件授权独立于模型的逐次工具调用审批。

投递在后台执行，等待队列最多 64 项。队列满时卡片记录跳过次数，服务忙或投递失败时显示失败状态。每次事件尝试一次，适合提示和状态展示。服务重启后恢复已启用的订阅，从新事件开始接收。最近回执与等待队列仅存于内存。更换订阅或服务地址的包升级需重新确认。停用会清空待投递事件并取消在途请求，已送达的事件由接收方处理。

## 插件管理与只读清单

参照 DeepSeek Harness 的插件管理方式，Web 管理后台不再提供空壳「发现插件 / 插件源」页面，而是收拢为「插件与 MCP」下的两个标签：

- **MCP 与扩展配置**：顶部直接管理标准 `mcpServers` JSON（本地命令型 / 远程 HTTP / SSE）与本地安装的工具插件，支持启用状态下一键「删除」（自动先停用并回收连接，仅保留 `data/<id>`）；下方为官方「功能扩展」，已卸载的扩展自动折叠进底部的「可安装的功能扩展」，且卸载后立即隐藏对应设置标签页。
  官方功能扩展可以直接在软件内安装。点击“安装”会使用随附的包，未随附时点击“下载安装”会从本项目对应版本的 GitHub Release 获取，并核对程序内置目录的校验值。安装完成后提示重启生效。下载失败可直接重试，离线环境也可使用“从本地文件安装”。程序构建缺少扩展所需依赖时，卡片会说明原因并禁用安装。

- **插件清单（只读）**：通过 `GET /api/v1/admin/resources/plugin-inventory` 展示 MCP 与工具插件、官方功能扩展以及默认折叠的内置核心宿主服务（`builtin.model-providers`、`builtin.memory`）的只读运行快照。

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

## 本地原地更新能力

`PluginManager.upgrade(...)` 在底层保留原子原地更新能力（含旧包备份回滚、授权代次轮换、保留 `data/<id>`、`config/<id>.json` 与加密凭据，以及权限/运行时/工具/Skill 变更复核），供后续需要时直接调用；不再暴露外部远程市场 `plugin.upgrade` 接口。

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
- Web 管理后台的“插件与 MCP”页：后台处理 MCP 导入、本地安装、启停、一键删除与只读清单。
- `personai/tools/registry.py`：把插件工具纳入现有工具表。
- `personai/tools/loop.py`：按插件策略进入现有权限判断和证据写入，将取消信号传入可取消工具。
- `packaging/personai.spec`：随便携版包含只读示例。

测试使用临时目录、模拟模型和真实 Python 子进程，覆盖恶意 ZIP、安装失败回滚、状态损坏、显式信任、包修改、工具说明变化、旧授权失效、取消/停用/退出/超时、真实 Host 拒绝未隔离进程及 SQLite 证据，以及 Qt 按钮安装/启用/卸载和 GUI 响应。不访问真实模型或安装第三方依赖。当前实测环境为 Windows，Linux 进程组分支尚未实机验证。

相关执行契约见 [架构对照与演进](architecture-reference.md) 和 [会话权限](agent-harness-architecture.md#为会话选择文件权限)。
