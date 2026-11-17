# 0019：会话工作区里的写文件与改文件工具

状态：已实现，待真机验证；用户 2026-11-17 裁定“按推荐来”，第 5 项按 [0020](0020-fewer-switches.md) 改为不加开关。日期：2026-11-17。核对代码基线：`3d1726d`。
来源：用户 2026-11-17 问“用桌宠做项目会不会产生测试文件”。核对后发现：桌宠空间的权限三档（只读 / 工作区可写 / 完全访问）照 DeepSeek Harness 做了，但内置工具里没有通用的写文件、改文件工具，“工作区可写”实际只能新建 `deliverables/` 下的文档。用户明确：“肯定是我自己项目能自己改啊。”

## 问题

- 能写文件的内置工具只有 `save_document`（`personai/tools/documents.py`）：只能在 `deliverables/` 下**新建** `.md`/`.txt`，不覆盖、不改代码；以及 `import_study_material`（只写学习库）。
- 所以就算会话开到“工作区可写”，桌宠也改不了用户选的项目里的任何代码。现在改代码只有两条路：外部 Codex Runner（默认关闭，用户机器上未开），或 `run_shell` 逐条命令（确认卡只看得到命令，看不到改动内容）。
- 权限框架已经具备写入所需的部分：`ToolCapabilities(filesystem='write')`、`file_targets` 声明目标、`PolicyEngine` 在只读会话要求升格到 `workspace-write`、写入目标限制在会话工作区内（`policy_engine.py` 对写入强制 `read_scope='workspace'`）、凭据路径拒绝（`security/paths.py`）、符号链接与重解析点拒绝（`agent/artifacts.py` 的 `safe_local_path`）。缺的只是工具本身。

## DeepSeek Harness 的做法（本地源码副本 `E:\gitcloneProject\deepseek-harness-master`，0.1.6-alpha.1，未联网核对上游）

- **两个工具**（`packages/fs/tool-fs/src/write.ts`、`edit.ts`）：
  - `write(file_path, content)`：新建或整体覆盖一个 UTF-8 文本文件。
  - `edit(file_path, old_string, new_string, replace_all?)`：字面替换；默认 `old_string` 必须恰好出现一次，出现多次就要求给更长的片段或显式 `replace_all`；`old_string` 与 `new_string` 相同直接拒绝。
- **先读再改**（`packages/fs/fs-observation-policy`）：按会话记录“读过哪个文件的哪个版本”。改一个已存在的文件，必须本会话读过它，且读过之后文件没被别人改过；否则拒绝并提示先读。新建文件要求目标原本不存在。
- **原子写入**（`packages/fs/fs-local/src/fsio.ts`）：先写到同目录的私有临时文件，再原子替换；拒绝二进制内容。
- **差异展示**：调用时和结果里都给出 diff 卡片（`presentCall` / `presentResult`），结果携带修改前后的文本。
- **权限**：`workspace-write` 预设是“工作区内可写”，审批策略 `ask`；`danger-full-access` 是 `never`。路径越出工作区要升格。

## 决定

**两个新工具**，照搬 DSH 的形状，名字与现有工具风格一致：

- `write_file(path, content)`：新建，或整体覆盖一个已读过的文件。
- `edit_file(path, old_string, new_string, replace_all=false)`：字面替换，默认必须唯一匹配。

`write_file` 声明 `ToolCapabilities(filesystem='write')`，`edit_file` 声明 `filesystem='read-write'`（它要读原文）；`file_targets` 返回目标路径，全部权限判断走现有 `PolicyEngine`，不另设通道。`PolicyEngine` 解析写入目标时本来就强制限在会话工作区内（即使完全访问档）。

**能写哪里**
- 只能写当前会话的工作区内（用户在桌宠空间新建会话时选的项目目录）。越出工作区一律拒绝，不提供升格到完全访问再写的路径（见裁定 3）。
- 一律拒绝：凭据路径（`sensitive_path`）、`.git`、`node_modules`、`venv`/`.venv`、`__pycache__`（`excluded_path`）、符号链接与重解析点、UNC/设备路径。
- 只处理 UTF-8 文本；前 8KB 含 NUL 视为二进制拒绝。单文件上限 1,000,000 字节（读写都查）。
- 符号链接与重解析点在路径**原样**上逐级检查（解析之前）：路径解析器会跟随目录联接再判断最终位置，工作区内的一个联接若指向工作区内另一处，解析器会放行，所以工具自己先查（同 `agent.artifacts.safe_local_path` 的做法）。

**先读再改**（照 DSH）
- 覆盖或编辑已存在的文件，必须本会话用 `read_file` 读过，且读取后文件的大小与修改时间没变；否则拒绝，并提示“先读一遍”。这样模型不会凭记忆整份覆盖，也不会覆盖用户刚在编辑器里改过的内容。
- 新建要求目标不存在；存在就按“覆盖已有文件”处理。
- 读取记录只在本会话内有效，进程内存保存，重启后需要重新读。

**写入方式**
- 同目录临时文件写完后原子替换；保留原文件的换行风格（CRLF/LF）与是否带 BOM。
- 写入成功后像 `save_document` 一样返回收据（路径、指纹、大小），进工具证据与验收。

**确认与展示**
- 只读会话申请升格时，确认卡显示文件路径和内容（`write_file` 显示正文前 1200 字；`edit_file` 显示替换前后片段）。可写会话不弹卡（裁定 1）。
- 例外：本轮读到疑似注入后，可写会话里这两个工具也要确认（加进 `security/injection.py` 的 `SENSITIVE_TOOLS`）。0005 记的“污染后写入仍会询问”只对名单里的工具成立；文件工具在可写会话里本来不问，不列进去，被注入的一轮就能直接改代码。
- 工具结果附上统一格式的差异（最多 4000 字），出现在执行详情里；收据进交付成果。
- 有 `edit_file` / `write_file` 时，工具提示词改为“可以直接改这个项目”，不再说“只能给出改动供用户应用”。

**哪些会话能用**（`security/execution.py` 的 `editing_source`，与 0009 的 `owner_shell_source` 同样只看宿主记录、只认根会话）
- 允许：桌宠空间的对话（`conversation.channel` 为 `desktop`，工作区是用户选的项目）；用户在桌宠空间手动创建的任务（`taskOrigin` 为 `manual`）。
- 拒绝：桌宠聊天（`pet`，工作区是 personAi 自己）、QQ、定时任务、书桌笺任务、本机接口创建的任务、子会话、来源不明。
- 两层：回合装配时把不允许的会话的这两个工具从工具表里拿掉（与命令行工具同一处，`agent/turn_assembly.py`）；工具执行时再查一次，表被拼错也会拒绝。

**没有开关**（[0020](0020-fewer-switches.md)）
- “工作区可写”这一档就是开关：只读会话不能写（可申请单次升格），可写会话直接写；桌宠聊天、QQ、定时任务、书桌笺任务的工具表里一律没有这两个工具。

## 验收方法（实现时）

- 写入只落在会话工作区内；`..`、绝对路径越界、`.git/`、`node_modules/`、`.env`、符号链接、UNC 各一例拒绝。
- 未读先改拒绝；读后文件被外部改动再改拒绝；读后改成功。
- `edit_file`：零次匹配、多次匹配（未给 `replace_all`）、`old_string == new_string` 各一例拒绝；`replace_all` 替换全部。
- CRLF 文件改后仍是 CRLF；带 BOM 的仍带 BOM；二进制拒绝。
- 只读会话写入走升格确认；工作区可写会话按裁定 1 的结果。
- 桌宠聊天、QQ、定时任务、书桌笺任务看不到这两个工具。
- 写到一半失败（磁盘满、被占用）原文件不变。
- 收据进工具证据，验收区可见。
- 反向对照：去掉“先读再改”、去掉唯一匹配、去掉 `.git` 拒绝、去掉原子替换，各自都有测试失败。
- 真机：用户在桌宠空间选一个自己的项目，让桌宠改一个小功能并补测试，确认卡看得到差异，改动出现在项目里。

## 备选

- **只开 Codex Runner**：不采用为唯一方案。它依赖本机 Codex CLI 与 ChatGPT 账号，改动发生在外部进程里，桌宠空间只拿到事件摘要，不能逐个文件审批；用户要的是桌宠自己能改。Runner 保留，两者并存。
- **只用 `run_shell` 写文件**：否决。确认卡只看得到命令，看不到改了什么；PowerShell 写文件的编码与换行容易出错。
- **补丁工具（apply_patch，一次改多个文件）**：暂不做。DSH 没有把它作为默认工具；先用 `edit_file` 逐处改，等有需要再加。
- **不要求先读**：否决。模型凭上下文里的旧版本整份覆盖，会冲掉用户在编辑器里刚做的修改。

## 后果

- 桌宠可以在用户选的项目里新建、修改文本文件，包括代码和测试。项目里会因此出现它写的文件，用户要用 Git 审查后再提交。
- 没有操作系统沙箱：边界靠应用层路径检查（与现有文件工具相同）。工作区内的任何文本文件都可能被改，包括构建脚本和配置。
- 模型上下文变大：两个工具定义约 1,500 字符；“先读再改”会多一次读取往返。
- `deliverables/` 的 `save_document` 保持不变，仍用于“只交付文档”的场景。

## 证据

| 层级 | 记录与限制 |
| --- | --- |
| 契约证据 | 无 CI 业务测试；`tools/check.py` 通过（tools → agent 没有新增直接依赖，新代码经 `file_sandbox` 已有的边取会话与收据；导入环仍 15） |
| 本地验证记录 | 2026-11-17：`tests/test_file_edit.py` 24 例（新建、先读再改、读后被改拒绝、只读会话升格与拒绝、可写会话读到注入后写入要确认、唯一匹配与 `replace_all`、CRLF 与 BOM 保留、二进制与不存在、写入失败原文件不变且不留临时文件、收据与差异、越界与 `..`、`.git`/依赖/凭据、工作区外与工作区内的目录联接、各会话来源与子会话），其中符号链接一例在本机因无权限跳过，同一规则由两例目录联接覆盖；13 处变异（从注入升格名单去掉 `write_file`、去掉先读再改、接受过期读取、接受多处匹配、不保留 CRLF、丢 BOM、去掉 .git/依赖检查、去掉重解析点检查、非原子写入、放开桌宠聊天、放开定时任务、放开子会话、接受二进制）全部被捕获。实现中发现：路径解析器会跟随目录联接再判断，工作区内联接若指向工作区内另一处会被放行，故改为在解析前按原样路径检查。全量 218 个模块 2992 例全过（装配快照一例按预期更新：没有桌宠空间会话时工具表不含这两个工具）；前端构建通过，43 个文件 273 例全过 |
| DSH 源码核对 | 2026-11-17：`packages/fs/tool-fs/src/write.ts`、`edit.ts`，`packages/fs/fs-observation-policy/src/index.ts`，`packages/fs/fs-local/src/fsio.ts` 与 `index.ts`，`packages/interaction/permission-presets`（预设与测试），本地副本 0.1.6-alpha.1，未联网核对上游 |
| 本项目代码核对 | 2026-11-17 在 `3d1726d`：`tools/documents.py`、`tools/capabilities.py`、`tools/policy_engine.py`（写入目标与升格）、`tools/file_sandbox.py`、`security/paths.py`、`agent/artifacts.py`（`safe_local_path`）、`tools/builtin.py`（`read_file`） |
| 真机验收 | 无 |

## 用户裁定（2026-11-17，“按推荐来”）

1. **工作区可写的会话里不再确认**，直接写，事后在执行详情里看差异（同 DSH 与 Codex 的 `workspace-write`）；只读会话照旧要升格确认。
2. **只读会话可以申请升格写入**，沿用现有“一次最窄升格”的强确认（与 `save_document` 相同）。
3. **工作区外一律不能写**，完全访问档也不行；要改别的项目就新建一个以那个项目为工作区的会话。
4. **桌宠聊天不开**：只在桌宠空间里选了项目目录的会话开放，避免在闲聊里改到 personAi 本身。
5. **不加开关**：原推荐“默认关闭”，同日用户质疑“啥都加开关”，按 [0020](0020-fewer-switches.md) 改为由权限档管控。
