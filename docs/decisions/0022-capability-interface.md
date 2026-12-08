# 0022：工具只经能力接口访问系统；读文件不再限于工作区

状态：第一部分（读文件范围、确认卡去掉输入框）与第二部分（能力接口与操作系统适配层，六步）均已实现，待真机验证。日期：2026-11-18。核对代码基线：`f745a1e`。用户 2026-11-18 “那做吧”。
来源：用户 2026-11-18 截图：只读会话里读 `E:\大数据可视化PJ` 的文件，模型改用 `run_shell`，同一轮弹了 3 次“高风险”确认（只读核对会话库副本：该会话 `read-only`，`agent_permission_events` 记 3 次询问）。用户：“需要授权的东西太多了……我感觉还是得开放”“按 deepseek harness 的来吧”，并给出五层结构（Agent / Policy Engine / Capability / OS Adapter / Isolation Runtime）与原则：“不要让 Agent 直接调用 Windows API，而是让 Agent 只能调用你定义的 Capability 接口，再由 Policy Engine 和 OS Adapter 执行。”裁定：“两个都做吧，0022 也写了。”

与其他记录的关系：修订 [0019](0019-workspace-file-editing.md)（写入范围不变）与 [0021](0021-sandboxed-workspace-shell.md)（沙箱内读取范围不变）；文件权限三档的“读取限于工作区”一句被本记录取代。[0008](0008-windows-sandboxed-plugin-execution.md) 的隔离后端成为第二部分 Isolation Runtime 的 Windows 实现。

## 问题

1. **读文件被限在会话项目里，模型就绕到不隔离的工具上。** `read_file` / `list_files` / `search_workspace` 只认会话工作区；要读别的目录，模型改用 `run_shell`。`run_shell` 不隔离，能改任何文件，还每条都弹强确认。限制读，反而把操作推到了更危险的工具上；确认多到用户不看就点。
2. **规则散在几处，上下两层定的不是同一套范围。** 允许 / 询问 / 拒绝在 `tools/policy_engine.py`；按渠道删工具在 `agent/turn_assembly.py`；工具执行时又各查一次来源；“读只限工作区”写在路径解析（`tools/policy.py` 的 `read_scope`）。隔离层（AppContainer）又比这些规则更严。
3. **工具代码自己调用系统。** Policy Engine 判完“允许”，干活的是工具本身：`builtin.py` 自己读文件、列目录，`file_edit.py` 自己写临时文件再替换，`learn_skill.py` 自己写文件，`command.py` 自己起 PowerShell 分词，Gal 插件直接调用 `win32gui`。路径检查各写一份，0019 实现时就漏过一次（解析器跟随目录联接）。

## DeepSeek Harness 的做法（本地副本 0.1.6-alpha.1）

- 读：`tool-fs` 的读工具经 `ctx.fs.resolve` 解析任意路径，没有工作区限制；`fs-sandbox` 只“限制模型对文件的写入与编辑，同时保留本地文件系统的读取行为”（`packages/fs/fs-sandbox/README.zh.md`）。
- 写：`workspace-write` 只允许写工作区与平台临时目录。
- 进程：Windows 上是 `WRITE_RESTRICTED` 受限令牌，只限写，“读取、网络与进程可见性仍在这套词汇之外”。
- 能力：工具只调用 `ctx.fs`、`ctx.shell`、`ctx.sandbox` 等服务，不直接调用系统；平台差异在各自的提供方包里。

## 决定

### 第一部分（本批已实现）

**读文件范围照 DSH 放开**

- 会话里的读文件、列目录、搜索可以用绝对路径访问这台电脑上的任何目录，三档权限都一样，不再需要申请完全访问。相对路径仍从会话工作区算起。
- 仍然拒绝：凭据（`security/paths.py` 的名单：`.ssh`、密钥后缀、`.env*`、浏览器 cookie 等）、设备与网络路径、符号链接与重解析点规则不变。
- **新增：PersonAI 自己的数据目录按真实位置拒绝**（`inside_app_data`）。源码运行时它叫 `.personai`，名单本来就有；打包版在 `%LOCALAPPDATA%\PersonAI`，名单拦不住，读的范围放开后这一处必须补上。
- 写入范围不变：只能写会话工作区（Policy Engine 解析写入目标时收窄到工作区；`file_sandbox.for_writing`）。实现中发现：路径解析器会对已收窄的配置再套一次会话配置，把写入目标重新放宽成“任意位置”；已改为会话已绑定且收窄过的配置不再被放宽，并有测试覆盖。
- `allowedPaths`（全局配置里对主工作区的前缀限制）照旧只作用于主工作区内的路径。
- 给模型的权限快照改为说明“可以用绝对路径读这台电脑上的其他目录，凭据与 PersonAI 数据除外”。

后果照实写：模型能读你电脑上任何非凭据文件，读到的内容会发给模型服务商（DSH 相同）。读到疑似注入的那一轮，读文件仍要先确认（`SENSITIVE_TOOLS`，不变）。

**确认卡去掉“修改要求”输入框**：只留“允许 / 拒绝”。想让它换个做法，拒绝后在对话里说。后端的 `revise` 决定保留（QQ、旧会话的回答兼容），界面不再发出。

### 第二部分：能力接口与操作系统适配层

按用户的五层结构，规则只在 Policy Engine 定一次，Isolation Runtime 在系统层按同一套规则再执行一次，不另定一套更严或更松的。

| 层 | 职责 | 现在的代码 | 要改的 |
| --- | --- | --- | --- |
| Agent | 模型决策、调用工具 | `tools/loop.py`、`agent/runtimes/chat_api.py` | 不变 |
| 工具（翻译层） | 把模型参数转成能力调用，把结果整理给模型 | `builtin.py`、`file_edit.py`、`shell.py`、`command.py`、`learn_skill.py`、Gal 插件 | 不再直接调用系统 |
| Policy Engine | 对每次能力调用判允许 / 询问 / 拒绝；渠道规则、权限档、注入升格 | `tools/policy_engine.py` + `turn_assembly.py` + 各工具的来源检查 | 收成一张规则表，其他地方只调用它 |
| Capability | 有限的几类接口，带目标资源 | `tools/capabilities.py` 只有声明，没有接口 | 新增接口（见下） |
| OS Adapter | 在本平台真正执行 | `security/execution.py`（只有进程沙箱一部分） | 文件、进程、网络、桌面都经这里 |
| Isolation Runtime | 系统级隔离 | `security/sandbox_windows.py`、`command_sandbox.py`、`job_process.py` | 范围由 Policy 的规则表算出，不另写 |

**能力接口（第一版）**

| 接口 | 目标资源 | 由谁执行 |
| --- | --- | --- |
| `fs.read(path, range)` / `fs.list(path, pattern)` / `fs.search(root, query)` | 路径 | 文件适配器：凭据、链接、编码、大小上限只实现一份 |
| `fs.write(path, bytes, expect)` / `fs.replace(path, old, new, expect)` | 路径与“读过的版本” | 文件适配器：原子替换、保留换行与 BOM、先读再改 |
| `process.run_confined(command, cwd, policy)` | 命令、工作目录、可写根 | 沙箱适配器（Windows：AppContainer + Job） |
| `process.run_unconfined(command, cwd)` | 命令、工作目录 | 进程适配器（Job，不隔离；只给 0009 的 `run_shell`） |
| `net.fetch(url)` / `net.search(query)` | 网址 | 网络适配器（已有的跳转校验、内网拦截） |
| `desktop.window(...)` / `desktop.input(...)` / `desktop.capture(...)` | 窗口、坐标 | 桌面适配器（Windows：win32；Gal 插件改为经此调用） |

每个接口调用都带上会话、目标资源与调用的工具；Policy Engine 只看这些判断，不看工具名里的含义。

**卡住它的检查**

`tools/check.py` 增加导入契约：`personai.tools` 与官方插件不得直接导入 `subprocess`、`ctypes`、`win32gui`、`win32api`、`win32process`、`httpx`，也不得调用 `open` 写文件；这些只出现在适配器模块里。和现有“工具不直接依赖 Agent”一样，用冻结的例外名单，迁移一个删一个，名单只能变短。

**实施顺序**（每步可单独提交、单独验收）

1. 文件适配器：把 `builtin.py` 的读、列、搜和 `file_edit.py` 的写搬过去，`learn_skill`、`save_document`、`import_study_material` 跟进。删除各处重复的路径检查。
2. Policy 规则表：读写范围、渠道规则（QQ、定时任务、子会话、桌宠聊天）、权限档、注入升格收到一处；`turn_assembly` 的按渠道删工具改为问规则表。
3. 进程适配器：`run_shell` 与 `run_command` 都经它；沙箱的可写根与工具链目录由规则表算出。
4. 网络适配器：`web_fetch` / `web_search`。
5. 桌面适配器：Gal 插件的窗口、按键、截图。插件包（0014）同步更新。
6. 导入契约收紧到零例外。

Linux、macOS 的适配器各自另立记录，第一版只有 Windows；没有适配器的平台明确报不支持，不退回直接调用。

**实施结果（2026-11-18）**

适配层放在 `personai/platform_adapter/`（不叫 `os`，免得和标准库同名读着混淆）：

| 模块 | 内容 | 迁过来的调用方 |
| --- | --- | --- |
| `files.py` | 读（大小上限、二进制判断）、遍历（跳过依赖与虚拟环境、可取消）、按原样路径查链接、独占新建、原子替换、不覆盖地写新文件、删文件 | `read_file`、`list_files`、`search_workspace`、`write_file`、`edit_file`、`save_document`、`learn_skill`；QQ 插件的存储目录与表情文件 |
| `processes.py` | 不隔离运行（Job）、沙箱运行（AppContainer + Job）、PowerShell 分词 | `run_shell`、`run_command` |
| `network.py` | 逐跳校验的抓取、逐跳校验的下载（可改写地址、每块回调）、DNS 解析、系统代理 | `web_fetch`、`web_search`、工具环的传输错误判断；QQ 插件的群图片与收藏表情下载 |
| `desktop.py` | 枚举与描述窗口、前台、切前台、投递点击与按键、屏幕区域截图、窗口缓冲截图、DPI | Gal 插件的 `window_control`、`input_sender`、`screen_capture`、`safety_guard`、`plugin` |
| `system_info.py` | 开机时间、CPU、内存、系统盘、电量（只读） | `get_system_status` |

规则表：`personai/security/capability_rules.py`。`classify()` 只看宿主记录给会话定类，`ALLOWED` 一张表回答 `owner_shell`、`edit_project`、`confined_command` 三项能力；`owner_shell_source`、`editing_source`、`command_source` 改为调用它。改之前逐类对比了 15 种会话（含子会话、QQ 工作区、无人值守手动任务、未知渠道），答案与理由一致，只有一处措辞变化：没有 `qq:` 工作区的 QQ 渠道聊天，改项目文件的拒绝理由从“这个渠道不能改项目文件”变为“QQ 会话不能改项目文件”。

检查：`tools/system_access.py`（由 `tools/check.py` 调用）扫描 `personai/tools` 与 `plugins`，发现直接导入 `subprocess`、`ctypes`、`win32*`、`httpx`、`socket`、`psutil`、`mss` 等，或直接写文件（`open`、`write_text`、`os.replace` 等）即失败。例外名单从 23 项迁到 0 项，现为空，只能保持为空。在 `personai/tools` 下放 5 种违规写法（写文件、`subprocess`、`win32gui`、`write_text`、`os.replace`），全部被发现。

没有迁的：`personai/security/` 下的隔离运行时（本来就是底层）；桌宠程序自己用的系统调用（`common/secret_store.py` 加密存密钥、`desktop/drag_gesture.py` 拖动、`perception/active_window.py` 看前台窗口），它们不经过工具，模型调不到，不在这条检查范围内。规则表目前覆盖三项会话能力；读写范围仍由路径解析与 `file_sandbox.for_writing` 决定，注入升格仍在 `security/injection.py`，以后要并进来另做。

## 备选

- **保持读文件限于工作区，只加“记住这个目录”**：不采用。仍要先撞一次拒绝，模型照样会先去试 `run_shell`；DSH 也不限读。
- **沙箱也照 DSH 改成只限写的受限令牌**：不采用（0021 已实测：无控制台窗口时崩溃 `0xC0000142`，`icacls` 认不出 `S-1-4` 写入 SID 而授权失败，能跑时 PowerShell 降为 ConstrainedLanguage）。AppContainer 保留；放开的是文件工具这一层的读。
- **一次性重写全部工具**：不采用。按上面六步逐个迁移，每步都有测试与反向对照。

## 后果

- 截图那种情况（读别的项目的文件）不再询问，也不会再推给 `run_shell`。
- 模型可读范围变成整台电脑（凭据与 PersonAI 数据除外），读到的内容会发给模型服务商。
- 第二部分完成后，新工具不能再自己调用系统；规则改一处即全局生效。代价是一次涉及所有工具的迁移。

## 验收方法

第一部分（本批）：

- 只读与可写会话都能读、列、搜工作区外的目录，不弹确认；写工作区外仍被拒（未开完全访问时直接拒绝，开了时走升格确认）。
- 凭据文件、PersonAI 数据目录（源码版与打包版两种位置）读不到。
- 主工作区的 `allowedPaths` 前缀限制仍生效。
- 确认卡没有输入框，只有“允许 / 拒绝”。
- 真机：在一个工作区是 personAi 的会话里让它读 `E:\大数据可视化PJ` 下的文件，不弹确认、不调用 `run_shell`。

第二部分每一步：该步迁移的工具不再直接导入系统模块（导入契约证明）；原有工具测试不改断言仍全过；反向对照：在适配器里去掉一项检查（凭据、链接、写入范围），对应测试失败。

## 证据

| 层级 | 记录与限制 |
| --- | --- |
| 契约证据 | 无 CI 业务测试；`tools/check.py` 通过（导入契约 3 条保持，导入环 15） |
| 本地验证记录 | 2026-11-18：新增 `tests/test_read_anywhere.py` 4 例（只读会话读其他目录不询问、写工作区外仍拒绝、数据目录与凭据读不到、打包版数据目录按位置识别并实际读不到）。旧测试 9 处断言写的是“读只限工作区”，按本记录改为“读可以、写不行”。实现中两处返工：① 写入目标被解析器重新放宽（见上）；② 第一版把数据目录判定放进凭据名单，名单也用于校验会话工作区，测试的临时数据目录在工作区下面，于是新建会话全被拒——改为只在“工作区外读取”这一支判定。全量 220 个模块 3016 例，只有 `tests.test_job_process` 一例失败，是 0021 记过的原有偶发（删临时目录时文件被占用）。前端：确认卡无输入框 1 例，共 276 例通过 |
| 第二部分本地验证 | 2026-11-18：每一步迁移后，原有工具测试不改断言全部通过；只有直接替换模块内部对象（patch `os.walk`、`win32gui`、`httpx.Client` 的位置）的测试改为替换适配层里的同一对象，`_download` 的测试按新签名调用。新增 `tests/test_capability_rules.py` 3 例。`tools/system_access.py` 例外 0 项，5 种放入的违规写法全部被发现。实现中修掉一处新增的导入环（规则表与 `execution.py` 互相导入，环从 15 变 16），已回到 15。全量 221 个模块 3019 例全过；`tools/check.py` 通过。已知原有问题（今天之前的提交上同样复现）：`test_provider_transport` 的取消用例单独跑会失败、跟在 `test_tools_loop` 后面跑则通过；几个模块在并发高时删临时目录报文件被占用 |
| 真机验收 | 无 |

相关：[0005](0005-session-scoped-approval.md)、[0008](0008-windows-sandboxed-plugin-execution.md)、[0009](0009-unrestricted-shell-tool.md)、[0019](0019-workspace-file-editing.md)、[0020](0020-fewer-switches.md)、[0021](0021-sandboxed-workspace-shell.md)、[提示注入防护](../prompt-injection-defense.md)。
