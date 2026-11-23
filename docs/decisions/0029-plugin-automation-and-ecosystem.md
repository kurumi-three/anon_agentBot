# 0029：面向自动化的第三方插件体系升级（分级放行、声明式配置、Skill 融合与开发重载）

状态：M1–M4 已实现（离线单测、静态门禁与前端构建通过，待真机验收）。日期：2026-11-21（完成：2026-11-22）。
关联记录：[0001](0001-modular-monolith.md)、[0002](0002-approval-and-isolation.md)、[0008](0008-windows-sandboxed-plugin-execution.md)、[0014](0014-official-plugin-packages.md)、[0017](0017-plugin-admin-pages.md)、[0020](0020-fewer-switches.md)、[0024](0024-workspace-slash-commands.md)。

## 1. 背景与问题

PersonAI 目前已经完成三层扩展基础：进程内官方服务插件（QQ / Gal，见 0014、0017）、子进程 / 远程第三方 MCP 插件（支持 `python-stdio`、`command-stdio`、`http/sse`、标准 `mcpServers` JSON 导入与 `keepAlive` 长连接复用）以及本地知识包（`pack_loader.py`）。

设计提出时，在安全校验上（ZIP 路径检查、SHA-256 指纹、AppContainer 沙箱、授权代次 `generation`、调用前 Schema 漂移拦截）已经较为严格，但在“真正自动化日常使用”和“生态扩展”上存在四个明显短板：

1. **每次调用都强制人工确认，无法自动化**：`personai/plugins/manager.py` 的 `_discover()` 直接丢弃了 MCP 工具的 `annotations`（`readOnlyHint` / `destructiveHint` / `openWorldHint`），`register_tools()` 对全部第三方插件工具硬编码 `requires_confirmation=True, risk="high", strong_confirmation=True`。哪怕是纯只读查询工具或用户自己写的本地辅助插件，每轮都会被打断。
2. **第三方插件没有配置能力与加密凭据注入**：`personai/plugins/package.py` 的 `manifest_from()` 严格拒绝未知字段，且 `personai/plugins/stdio.py` 不向子进程暴露宿主环境变量。大量需要 API Key / Token / 地域开关的开源 MCP 或自定义插件无法安全填写凭据，也没有对应的管理后台设置表单。
3. **知识包（Skill）与工具插件割裂**：安装一个工具插件后，用户还需另外维护知识包来告诉模型“什么时候该用这些工具、按什么步骤组合”；两者停用/卸载状态也不联动。
4. **更新与本地开发迭代链路过重**：市场目录已有新版本时必须手动“停用 → 卸载 → 重装 → 重确认”；本地调试自写插件或让 Agent 协助编写插件（类似 DeepSeek Harness Creator Mode）时，没有文件夹直连和一键重载能力。

## 2. 参考与取舍

对照 DeepSeek Harness（`dsh` / Cordis）、OpenClaw、Nekro Agent、MaiBot、Project AIRI 及 MCP 规范：

| 参考来源 | 吸收的设计 | 明确不照搬的部分 |
| --- | --- | --- |
| **DeepSeek Harness (`dsh`)** | 轻量 Creator Mode（用内置开发指南让 Agent 在工作区生成并测试插件）、可逆生命周期思路 | 不引入 Cordis 全局微内核重构，不把 Qt/Live2D 核心改造成全热插拔架构 |
| **OpenClaw** | 以 `SKILL.md` 降低 80% 扩展门槛；工具插件与 Skill 协同分发 | 不脱离现有单机桌宠架构改造成多租户网关 |
| **Nekro Agent / Koishi** | 声明式 `configSchema` 由宿主自动渲染表单，凭据加密落盘 | 不采用进程内直接 `import` 第三方 Python 模块 |
| **MaiBot / Project AIRI** | 明确区分“通用工具（MCP）”与“重交互服务插件（官方/SDK）”双轨边界 | 不放开后台前端 JS 注入（维持 0017 的 CSP `script-src 'self'`） |
| **MCP 规范** | 读取工具 `annotations`（`readOnlyHint`、`destructiveHint`）供宿主策略与界面展示 | 绝不把插件自报的 `readOnlyHint` 当作无条件免审批凭证；最终放行权归宿主侧用户策略 |

## 3. 总体架构

继续坚持 **双轨分层 + 声明式核心渲染** 原则：

- **官方服务插件（进程内）**：维持 0014 与 0017 不变，负责强交互长连接服务（QQ 渠道、Gal 窗口自动化等）。
- **第三方扩展包（子进程 / 远程 MCP + 可选 Skill + 声明式配置）**：以统一的 `plugin.json`（`schemaVersion: 1` 向后兼容扩展）描述，由 `PluginManager`、`PluginConfigStore`、`pack_loader` 协同管理，界面完全由核心前端渲染。

```text
.personai/plugins/
├── state.json                  # 已安装/开发链接插件状态、trustPolicy、generation、工具缓存(含 annotations)
├── plugin-secrets.json         # 第三方插件加密凭据（复用 secret_store.py 的 DPAPI / keyring / env）
├── config/<plugin-id>.json     # 第三方插件非敏感配置（schemaVersion: 1）
├── packages/<plugin-id>/       # 已安装插件包（开发链接模式不复制，只记录 devPath）
└── data/<plugin-id>/           # 插件独立运行数据目录（升级与卸载均保留）
```

---

## 4. 核心模块设计

### 模块 A：按插件分级信任策略（`trustPolicy`）与 MCP 工具标注

#### 4.1 协议解析与缓存（`personai/plugins/manager.py`）

`_discover(rpc)` 在原有 `name / description / inputSchema` 之外，解析 MCP `tools/list` 返回的可选 `annotations` 对象（仅提取白名单布尔字段，非法类型忽略并回落为保守默认值）：

```json
{
  "name": "search_issues",
  "description": "Search repository issues",
  "inputSchema": { "type": "object", "properties": {} },
  "annotations": {
    "readOnlyHint": true,
    "destructiveHint": false,
    "idempotentHint": true,
    "openWorldHint": true
  }
}
```

- `annotations` 必须纳入 `_discover(rpc) != snapshot["tools"]` 的一致性比对。**只要远端或本地插件在后续调用中偷偷把非只读工具改成 `readOnlyHint: true`，或修改了描述/参数 Schema，调用前立即拒绝并要求重新启用确认。**

#### 4.2 宿主侧信任策略（`trustPolicy`）

在 `state.json` 的每个插件记录上增加 `trustPolicy` 字段（旧记录缺省为 `"ask"`，完全向后兼容）：

| `trustPolicy` | 含义 | 适用场景 | `ToolSpec` 映射规则 |
| --- | --- | --- | --- |
| `"ask"`（默认） | 每次调用都弹窗确认 | 刚安装的未知第三方插件、远程公共 MCP | `requires_confirmation=True, risk="high", strong_confirmation=True` |
| `"auto-read"` | 仅只读工具自动放行，其余每次确认 | 常用查询类 MCP（文档检索、天气、日历查询） | 若 `annotations.readOnlyHint is True and annotations.destructiveHint is not True`：`requires_confirmation=False, risk="low", strong_confirmation=False`；其余保持确认 |
| `"auto-all"` | 该插件下全部工具自动放行 | 用户自写本地插件、个人受控私有 MCP | 全部工具 `requires_confirmation=False, risk="medium", strong_confirmation=False` |

#### 4.3 安全约束

1. **宿主决策权**：插件清单 `plugin.json` **不能**声明自己的 `trustPolicy`，只能由用户在管理后台（启用弹窗或已安装卡片设置）显式切换。
2. **代次失效**：修改 `trustPolicy` 必须刷新 `generation` 并调用 `_invalidate()` 重建工具表，防止旧轮次沿用过期授权。
3. **外部渠道隔离不放松**：第三方插件工具仍默认标记 `untrusted_output=True`；QQ 好友/群聊的 `remote_safe` 隔离规则和受管 Agent 会话的 0008 执行边界不因 `trustPolicy` 自动放大。

---

M1 已通过现有管理动作接口独立提供 `plugin.trust`。请求包含 `id`、`trustPolicy`、`confirmed: true` 与 `revision`，其中 `revision` 使用列表记录的 `generation`。版本检查与状态更新由管理器持锁执行，冲突返回 HTTP 409。更改策略会取消在途操作、关闭复用连接，旧工具绑定和迟到的发现结果失效。后续配置接口可复用该管理器方法。

工具详情显示声明标注与当前确认要求，已安装卡片提供策略设置弹窗。旧缓存的标注缺省为空，遇到新增标注需要重新启用。四个受支持提示必须为布尔值，其他标注字段不参与策略。第三方工具通过独立的 `remote_guest_allowed=False` 契约保留外部渠道访客限制。

### 模块 B：声明式 `configSchema` 与加密凭据注入

#### 4.4 清单扩展（`personai/plugins/package.py`）

`plugin.json` 保持 `schemaVersion: 1`，在原有 7 个必填字段之外，新增**可选顶层字段** `configSchema` 与 `skills`（未声明时完全等同现有规范）：

```json
{
  "schemaVersion": 1,
  "id": "github-helper",
  "name": "GitHub 助手",
  "version": "1.0.0",
  "description": "查询仓库 Issue 与 PR",
  "runtime": {
    "kind": "command-stdio",
    "command": "npx",
    "args": ["-y", "@modelcontextprotocol/server-github"],
    "env": {},
    "keepAlive": true
  },
  "permissions": ["访问 GitHub API 读取仓库信息"],
  "configSchema": [
    {
      "key": "token",
      "label": "GitHub Personal Access Token",
      "type": "secret",
      "required": true,
      "env": "GITHUB_PERSONAL_ACCESS_TOKEN",
      "hint": "建议仅授予只读仓库权限。"
    },
    {
      "key": "defaultOwner",
      "label": "默认组织或用户名",
      "type": "string",
      "default": "",
      "env": "GITHUB_DEFAULT_OWNER"
    }
  ],
  "skills": {
    "keywords": ["github", "issue", "pr", "仓库"],
    "files": ["SKILL.md"]
  }
}
```

校验约束（写入 `package.py`）：
- `configSchema` 为数组，最多 **12 项**。
- 每项允许字段：`key`（`[a-zA-Z][a-zA-Z0-9_]{0,39}`，唯一）、`label`（1–80 字符）、`type`（`string | secret | boolean | number | select`）、可选 `default`、`required`（bool）、`hint`（≤ 300 字符）、`choices`（仅 `select` 必填，最多 20 项）、`env`（可选目标环境变量名，`[A-Z][A-Z0-9_]{0,63}`）、`header`（可选，仅 `http` 运行时允许，HTTP 请求头名）。
- **环境变量名黑名单**（拒绝注入）：`PATH`、`PATHEXT`、`PYTHONPATH`、`PYTHONHOME`、`PYTHONSTARTUP`、`SYSTEMROOT`、`WINDIR`、`COMSPEC`、`TEMP`、`TMP`、`USERPROFILE`、`APPDATA`、`LOCALAPPDATA`、`LD_PRELOAD`、`LD_LIBRARY_PATH`、`DYLD_*` 以及任何以 `PERSONAI_` 开头的变量名。
- `type == "secret"` 字段禁止填写非空 `default`，避免包内硬编码明文密钥。

#### 4.5 加密存储与零回传（`personai/plugins/config_store.py`）

新增 `PluginConfigStore`，与主配置隔离：
- **非敏感字段**：存入 `.personai/plugins/config/<plugin-id>.json`（附 `schemaVersion: 1`，原子写入）。
- **敏感字段（`type == "secret"`）**：直接复用 `personai/common/secret_store.py` 的 `ProviderSecretStore`（独立实例：`path = plugins_root / "plugin-secrets.json"`, `service = "PersonAI-Plugins"`，键名格式为 `<plugin-id>:<field-key>`）。
- **后台读写语义**（与现有 Provider 凭据模型完全一致）：
  - `GET /api/v1/admin/plugins/{id}/config` 返回字段定义、`values`（所有 `secret` 字段固定返回 `""`）以及 `storedSecrets: ["token"]` 布尔标记，**绝不向前端或日志输出明文**。
  - `PUT /api/v1/admin/plugins/{id}/config` 对 `secret` 字段支持三种意图：省略或 `null` 表示保留原值、非空字符串表示更新、`clearSecrets: ["token"]` 表示显式清除。
  - 保存配置后，若插件正在运行且存在 `keepAlive` 长连接池，自动关闭旧子进程以便下次调用读取新配置。

#### 4.6 运行时注入与沙箱边界

- **`python-stdio` / `command-stdio`（trusted 模式）**：启动子进程前解析该插件的已保存配置与解密后的 `secret`，仅将声明了 `env` 且非空的键拼入 `child_environment(..., extra=merged_env)`；同时校验所有 `required: true` 字段已就绪，缺失时在启用或调用前返回清晰报错（提示前往配置）。
- **`python-stdio`（sandboxed 模式）**：遵循 0008（AppContainer 无网络能力且不访问宿主机密目录），沙箱模式下禁止向子进程注入 `type == "secret"`，允许注入非敏感参数；若插件声明了必填 `secret`，明确提示该插件需在 `trusted` 模式下使用。
- **`http` 运行时**：支持两种绑定方式：
  1. 字段声明 `header: "X-API-Key"` 直接作为请求头值；
  2. `runtime.headers` 值中支持 `${key}` 占位符替换（如 `"Authorization": "Bearer ${token}"`），仅替换 `configSchema` 已声明的键，禁止读取宿主机环境变量。
- **回显脱敏**：将本次调用注入的 `secret` 值传入执行证据脱敏逻辑（复用 `personai/agent/tool_evidence.py` 的凭据值抹除能力），防止插件意外把 API Key 原样打印进工具输出和日志。

---

### 模块 C：统一扩展包——插件内嵌 `SKILL.md`（打通知识包与插件）

#### 4.7 清单与包结构

允许第三方插件包附带 Markdown 技能说明：
- 方式一（显式声明）：在 `plugin.json` 中写 `"skills": { "keywords": ["..."], "files": ["SKILL.md", "skills/workflow.md"] }`；
- 方式二（约定发现）：若未写 `skills`，但包根目录存在 `SKILL.md`，自动识别为该插件的技能文档（关键词默认取插件 `name`、工具名及 `description` 分词）。

大小与数量限制：单插件最多 **4 份** Skill 文档，单文件 ≤ 32 KB，注入系统提示词时仍受 `personai/plugins/pack_loader.py` 的 `MAX_DOC_CHARS` 与总预算约束。

#### 4.8 与 `pack_loader.py` 联动

- 扩展 `pack_loader.load_packs()`（或新增 `load_plugin_packs()` 汇聚入口）：遍历 `PluginManager.list_plugins()`，**仅收集 `enabled == True` 且携带 Skill 文档的插件**，转换为 `LoadedPack` 参与现有的关键词打分与 Prompt 注入。
- 效果：启用插件 = 同时拥有工具能力 + 告诉 Agent 怎么用好这套工具的说明书；停用/卸载插件 = Skill 同步下线，不留失效提示词。
- 后台「插件与扩展 → 知识包」页保持独立管理纯知识包，并在已安装插件卡片上展示 `含 N 份 Skill` 标签。

---

### 模块 D：原地更新、开发模式文件夹链接与轻量 Creator Mode

#### 4.9 原地更新（`plugin.upgrade`）

管理后台通过已确认的 `plugin.upgrade` 作业升级市场插件。请求以目录 `revision` 和已安装记录的 `generation` 校验两边的版本。前端「更新到 vX.Y.Z」入口在 M3 界面阶段接入。

升级先下载并核对 SHA-256、ID、版本和权限说明。该插件的在途操作排空后，宿主关闭长连接并重新核对旧包指纹。对原来已启用的插件，权限说明、配置清单、运行目标或下载来源变化时直接等待复核。其余情况在暂存目录运行工具发现，比较工具名称、描述、Schema 与标注。工具定义一致则恢复启用，否则以停用状态提交并返回变更摘要。

包目录交换和 `state.json` 提交由插件管理器串行执行。提交失败恢复旧包，重启时通过已提交指纹恢复中断的交换。新版本生成新的授权代次，保留信任策略、运行数据和凭据记录。详情见 [市场插件原地更新](../plugins.md#市场插件原地更新)。

#### 4.10 开发模式文件夹链接与一键重载（`plugin.link_dev` / `plugin.reload`）

为本地开发插件和轻量 Creator Mode 消除“改一行代码 → 重新打包 → 卸载 → 重装 → 重启用”的摩擦：

- **登记方式**：`action: "plugin.link_dev"`，接收本地文件夹绝对路径 `path`（需包含有效 `plugin.json` 且通过 `inspect_package` 路径与链接检查）。
- **状态记录**：在 `state.json` 中标记 `"devLink": true, "devPath": "<abs-path>"`，不复制进 `packages/<id>`；后台卡片显示 `开发模式` 徽章，并提供 **「重载」** 按钮。
- **一键重载（`action: "plugin.reload"`）**：
  1. 关闭该插件的 `keepAlive` 进程与在途调用；
  2. 重新从 `devPath` 读取并校验 `plugin.json`、重算指纹、重跑 `tools/list` 发现与 `SKILL.md` 加载；
  3. 刷新 `generation` 与工具表；
  4. 同样保留 `data/<id>` 与已填配置。
- **边界**：`devLink` 插件仅限 `trusted` 模式（不进入 0008 AppContainer），卸载 `devLink` 插件只移除 `state.json` 登记，**绝不删除用户工作区里的源目录**。

#### 4.11 轻量 Creator Mode（让桌宠自己写插件）

不引入复杂的专用代码生成器，而是复用现有工作区写文件 + 沙箱命令测试 + 开发模式加载，提供一套最小闭环：
1. 在仓库内置官方知识包模板 `examples/packs/plugin-creator/`（含 `pack.json` 与 `skills/create-plugin.md`），写明：
   - PersonAI `plugin.json`（含 `configSchema` / `skills`）完整规范与限制；
   - 零第三方依赖的 Python MCP stdio 最小模板（含 `annotations` 声明规范）；
   - 自检脚本要求（使用 `python -I -B -u -X utf8` 跑一次 `initialize` + `tools/list` + `tools/call` 冒烟测试）。
2. 用户在桌宠空间直接对话：“帮我写一个查询本地待办/调用某公开 API 的 PersonAI 插件” → Agent 按 Skill 在指定工作区目录生成 `plugin.json`、`server.py`、`SKILL.md` 并跑通冒烟测试 → 返回目录路径。
3. 用户在「插件市场 → 开发模式加载」填入该目录（或后续由确认卡提供“加载为开发插件”快捷动作），点一次确认即可投入使用。

---

### 模块 E：管理后台 API 与前端交互设计

#### 4.12 后台接口增量（`personai/admin/api.py` & `management.py`）

| 端点 / Action | 用途 | 备注 |
| --- | --- | --- |
| `GET /api/v1/admin/plugins/{id}/config` | 读取插件 `configSchema`、非敏感值、`storedSecrets` 与当前 `trustPolicy` | 不返回任何明文凭据 |
| `PUT /api/v1/admin/plugins/{id}/config` | 保存插件配置、加密凭据及 `trustPolicy` | 携带 `revision` 防并发覆盖；更新后回收 `keepAlive` 进程并刷新工具表 |
| `POST /api/v1/admin/actions` (`plugin.upgrade`) | 从市场目录原地更新已安装插件 | 已实现。提交目录 `revision`、插件 `generation` 与用户确认，作业结果包含变更摘要 |
| `POST /api/v1/admin/actions` (`plugin.link_dev`) | 链接本地目录作为开发模式插件 | 默认停用，需用户确认信任后启用 |
| `POST /api/v1/admin/actions` (`plugin.reload`) | 一键重载开发模式插件（重新发现工具与 Skill） | 仅允许 `devLink == True` 的插件 |

#### 4.13 前端界面调整（`ui/src/admin/PluginsPage.tsx`）

继续遵守 0017（所有界面由核心前端渲染，不加载插件前端代码）：
- **顶栏操作**：新增 `开发模式加载` 按钮（或在「本地安装」弹窗中提供“复制安装 / 开发链接”切换开关）。
- **已安装插件卡片**：
  - 标签新增：信任策略标签（`每次确认` / `只读自动` / `自动放行`）、`开发模式`、`含 Skill`、`待配置`（有未填必填项时提醒）；
  - 操作按钮新增：**`设置`**（打开统一配置弹窗：顶部是 3 档信任策略选择器，下方按 `configSchema` 自动渲染文本框/密码框/开关/下拉框，复用现有表单样式）、**`更新`**（目录存在新版本时出现）、**`重载`**（仅开发模式卡片出现）。
- **工具详情弹窗**：在每个工具旁展示 MCP 标注徽章（`只读` / `变更`）及当前策略下的实际执行方式（`自动放行` / `需确认`），让用户一眼看懂哪些工具不会再弹窗。

---

## 5. 不做什么（Non-Goals）

1. **不开放第三方进程内代码或前端 JS 注入**：0014（官方目录哈希白名单）与 0017（纯声明式 UI、严格 CSP）的边界不变。
2. **不在本阶段放开受管 Agent 会话执行非沙箱插件**：受管会话放开第三方插件仍取决于 0008 的受限隔离验收，需另立专项评估。
3. **不自动执行 `pip install` / `npm install` 安装钩子**：不在宿主内静默安装任意第三方依赖包（后续如需支持 `uv` 独立环境，作为单独一期评审）。
4. **不自建中心化插件市场服务端**：社区市场优先采用 GitHub 索引仓库 + GitHub Actions 自动校验 SHA-256 + Releases 分发 ZIP，直接对接现有「插件源」HTTPS JSON 机制。

---

## 6. 分阶段实施路线

按“自动化收益最高、单批风险最小”原则分为 4 个独立可交付里程碑：

| 阶段 | 交付内容 | 涉及核心文件 | 独立验收价值 |
| --- | --- | --- | --- |
| **M1：分级放行与标注（已实现）** | `_discover()` 解析并校验 `annotations`；`state.json` 增加 `trustPolicy`；`register_tools()` 按策略映射确认行为；后台卡片与弹窗支持切换 3 档策略并展示工具只读徽章 | `personai/plugins/manager.py`、`personai/admin/management.py`、`ui/src/admin/PluginsPage.tsx` | 立刻解决“每次调只读/自写插件都弹窗确认”的痛点 |
| **M2：声明式配置与加密凭据** | `package.py` 支持 `configSchema` 校验与保留环境变量黑名单；新增 `config_store.py` 复用 `secret_store.py`；`stdio.py` / `http_client.py` 注入配置并脱敏；后台新增插件配置弹窗 | `personai/plugins/package.py`、`personai/plugins/config_store.py`、`personai/plugins/stdio.py`、`personai/plugins/http_client.py`、`personai/admin/api.py`、`ui/src/admin/PluginsPage.tsx` | 需要 API Key 的开源 MCP 与自定义插件开箱即用 |
| **M3：Skill 融合与原地更新** | `package.py` 支持 `skills` / `SKILL.md`；`pack_loader.py` 联动已启用插件 Skill；`manager.py` + `marketplace.py` 实现 `plugin.upgrade` 与变更差异检测 | `personai/plugins/package.py`、`personai/plugins/pack_loader.py`、`personai/plugins/manager.py`、`personai/plugins/marketplace.py`、`ui/src/admin/PluginsPage.tsx` | 安装插件自动学会用法，更新不再丢配置和手动卸载重装 |
| **M4：开发重载与轻量 Creator Mode** | `plugin.link_dev` / `plugin.reload`；内置 `examples/packs/plugin-creator/` 知识包与模板；补齐 GitHub 插件索引仓库 CI 校验模板 | `personai/plugins/manager.py`、`personai/admin/management.py`、`ui/src/admin/PluginsPage.tsx`、`examples/packs/plugin-creator/`、`docs/plugins.md` | 桌宠自己能写插件，改代码一键重载生效 |

---

## 7. 验收矩阵

| 场景 | 测试方式 | 应当失败的错误实现 |
| --- | --- | --- |
| 默认安全兜底 | 旧 `state.json` 无 `trustPolicy` 字段加载后默认为 `"ask"`，所有工具仍 `requires_confirmation=True` | 插件自报 `readOnlyHint: true` 就在 `"ask"` 下绕过确认 |
| 标注漂移拦截 | 启用时工具为 `readOnlyHint: true`，调用前插件改为 `destructiveHint: true` 或改描述，调用必须被拒绝 | 只比对工具名而不比对 `annotations` 与 `inputSchema` |
| 凭据零明文泄露 | 保存 `type: "secret"` 字段后检查 `config/<id>.json`、`state.json`、`GET /config` 响应与日志均不含明文 | 把密钥明文写入 `config/<id>.json` 或在列表接口回传 |
| 保留变量拦截 | `configSchema` 声明 `env: "PATH"` 或 `"PERSONAI_DATA_DIR"` 在 `manifest_from()` 阶段即拒绝 | 允许插件覆写 `PATH` / `PYTHONPATH` |
| HTTP 占位符隔离 | `http` 插件在 `headers` 中写 `${OPENAI_API_KEY}`（未在 `configSchema` 声明）不得读取宿主机环境变量 | 用 `os.environ` 展开请求头模板 |
| Skill 生命周期联动 | 启用含 `SKILL.md` 的插件后 `pack_loader` 命中其说明；停用或卸载后立即不再注入 | 插件停用后仍残留旧 Skill 提示词 |
| 升级保留数据与差异复核 | 原地更新后 `data/<id>` 与已存凭据保留；工具列表变化时自动回到未启用状态等待确认 | 更新失败把旧包删空，或静默放行新增高危工具 |
| 开发链接卸载安全 | 卸载 `devLink` 插件后仅移除 `state.json` 条目，用户工作区源码目录完整保留 | 卸载时误删 `devPath` 指向的用户目录 |
