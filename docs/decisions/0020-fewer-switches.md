# 0020：去掉不需要的功能开关

状态：已实现，2026-11-17 真机确认（`ff727e1`）；同日补充移除“工具权限”页，待真机看一眼。日期：2026-11-17。核对代码基线：`3d1726d`。
来源：用户 2026-11-17：“我的怎么啥东西都要去加个开关啊，deepseek harness pi 之类的 agent 都是这样？”“得整改啊，我这啥功能都加个开关，你评估一下哪些功能不需要开关，给去掉。”

## 问题

几乎每加一个工具，就加一个“默认关闭、关着时连工具定义都不注册”的开关（`tools.webAccess`、`tools.learnSkill`、`tools.schedule`、`tools.selfConfig`、`tools.shell`、`tools.uiAutomation`、`decision`、`modelFallback`……）。用户机器上这些开关**全部被打开了**，开关对他只多一步。

同类 agent 不这样做：

- **DeepSeek Harness**（本地副本 0.1.6-alpha.1，`packages/bundle/base/cordis.patch.yml`）：读写改文件（`tool-fs`）和命令工具（Windows 上 `tool-pwsh`）默认装上，没有单独开关；新会话固定 `workspace-write` + `ask`，管控靠权限档与审批。
- **Pi**（`badlogic/pi-mono`，现迁至 `earendil-works/pi`）：默认给 `read`、`write`、`edit`、`bash`，不审批；收紧用启动参数 `--tools` 白名单（[README](https://github.com/badlogic/pi-mono)、[settings.md](https://github.com/badlogic/pi-mono/blob/main/packages/coding-agent/docs/settings.md?plain=1)）。

真正管安全的是：会话权限档（只读 / 工作区可写 / 完全访问）、需要时的确认、按渠道写死的规则（QQ、定时任务、子会话能用什么）。这三样都已存在，与开关无关。

## 判定标准

一个开关留下，至少满足一条：

1. **会自己启动后台行为**（没人发话也会跑：截图、监听麦克风、巡检）。关掉它是“别在后台做这件事”，权限档管不到。
2. **会把数据送出本机，而用户未必知道**（且不是用户这一句话直接要求的）。
3. **不隔离执行任意代码 / 操控桌面**，且事后无法撤销。
4. **要用户先填配置才有意义**（填了配置就是启用，不需要另一个布尔值）。

只是“给模型多一个工具”、每次调用都有确认、或用户说了才会做的事，不需要开关。

## 逐项结论

| 开关 | 现在挡住什么 | 结论 | 理由 |
| --- | --- | --- | --- |
| `tools.webAccess.enabled`（联网搜索与网页读取） | `web_search`、`web_fetch` 不注册 | **去掉** | 用户让它查才会查；搜索词与网页内容本来就要发给模型。封网会话（完全访问后）照旧拒绝，域名黑白名单保留 |
| `tools.learnSkill.enabled`（自学技能） | `learn_skill` 不注册 | **去掉** | 每次学习都要确认，且有安全审查；只写 `knowledge/learned/` |
| `tools.schedule.enabled`（桌宠管理定时任务） | 建 / 删 / 看定时任务、精读项目四个工具不注册 | **去掉** | 建、删都要确认；看列表是只读 |
| `tools.selfConfig.enabled`（允许桌宠申请调整权限） | `set_capability` 不注册 | **连工具一起删** | 它唯一的用途是让桌宠自己打开 `webAccess`/`uiAutomation` 开关。联网开关去掉后只剩界面自动化，而界面自动化属于 Gal 插件、开启前必须先填进程白名单，用户自己在设置页打开更直接。`approvedCapabilities` 授权记忆随之删除 |
| `decision.enabled`（允许显式调用本地模型） | `decision.decide()` 返回 None | **去掉，连同“本地模型”设置页** | 2026-09-28 起没有任何代码调用 `decide()`（`docs/triage.md`）。开关挡住的是一个没人调的接口。模型与设备设置项、测试用环境变量 `PERSONAI_DECISION_ENABLED` 保留，将来接入时由调用方决定 |
| `modelFallback.enabled`（0018 备用模型） | 名单存在也不换家 | **去掉，名单非空即生效** | 名单本身就是用户的明确选择；“选了名单但不开”没有用处。清空名单 = 关闭 |
| `scheduler.enabled`（定时任务心跳） | 到点不执行任何定时任务 | **去掉** | 定时任务是用户（或经确认的桌宠）建的；不想跑就删掉或停用那一条（每条任务自带 `enabled`）。全局再挡一层是重复 |
| `tools.shell.enabled`（`run_shell`，0009） | 命令工具不注册 | **保留** | 标准 3：不隔离、以用户身份执行、无法撤销。0009 由用户裁定“默认关闭”，0012 也依赖它。用户已打开 |
| `tools.uiAutomation.enabled` + 进程白名单（Gal 插件） | 点击 / 按键工具不注册 | **保留** | 标准 3：操控真实窗口。属于 Gal 插件的设置（0013、0017） |
| `tools.codexRunner.enabled` | 选外部 Runner 的任务启动即失败 | **保留** | 标准 3、4：启动外部 CLI 进程，且要先配可执行文件 |
| `tools.allowFullAccess`（允许会话选完全访问） | 新会话不能选 `danger-full-access` | **保留** | 这是权限档本身的上限，不是功能开关 |
| `vision_watcher.enabled`（后台屏幕感知） | 不定时截图 | **保留** | 标准 1、2：后台截图并发给视觉模型 |
| `speechInputEnabled` / `speechAlwaysListeningEnabled` / `voiceEnabled` / `speechBargeInEnabled` | 麦克风、朗读 | **保留** | 标准 1：设备与后台监听；用户偏好 |
| `deskNotes.enabled`（书桌笺巡检） | 不扫描 `desk/` | **保留** | 标准 1：后台巡检并自动开工 |
| `notifications.enabled`（系统通知） | 不弹系统通知 | **保留** | 用户偏好，不是权限 |
| `autoReview.enabled` / `autoReview.readArtifacts` | 不额外调用评审模型 / 不发文件节选 | **保留** | 标准 1、2：任务结束后自动多花一次模型调用；节选会把文件内容送出 |
| `autoMemoryEnabled` / `conversationHabitsEnabled` / 召回与摘要、向量检索的开关 | 后台抽取、压缩、发向量服务 | **保留** | 标准 1、2：每轮后台调用模型或第三方向量服务 |
| `plugins.gal.enabled` | Gal 插件 | **保留** | 插件启停（0013） |
| `tools.enabled`（工具总开关） | 所有工具 | **保留** | 排障用的总闸，管理页不显示 |

## 去掉开关之后，靠什么管

- **联网**：会话的 `network_blocked`（完全访问后永久封网）、域名黑白名单、QQ 群聊的窄白名单（0010）照旧；QQ 好友过滤按能力排除。去掉开关后，QQ 主人私聊与好友能否搜索仍按 0010 的固定名单决定，不因全局表多了工具而扩大。
- **写数据的工具**（学技能、建删定时任务、精读）：每次调用的确认不变。
- **定时任务**：每条任务自己的 `enabled` 与删除。

## 兼容

- 旧配置里留着的 `tools.webAccess.enabled`、`tools.learnSkill.enabled`、`tools.schedule.enabled`、`tools.selfConfig.*`、`decision.enabled`、`modelFallback.enabled`、`scheduler.enabled` 一律忽略，不报错、不迁移、不删除（用户手里的文件不动）。
- **例外，行为会变的情况**：用户若曾**主动关掉**其中某项（值为 `false`），去掉开关后它会变成可用。本机核对：用户这几项全是 `true`，不受影响。
- `tools.webAccess` 段里的其它设置（结果数、超时、域名名单、搜索后端）保留，读法不变。

## 验收方法

- 配置里没有这些键、或这些键为 `false` 时：联网、学技能、定时任务管理工具都注册；备用名单非空即换家；定时任务到点执行。
- 封网会话里联网工具仍被拒；QQ 群聊、好友的工具表与改动前一致。
- `set_capability` 不再出现在任何工具表里；`approvedCapabilities` 不再被读写。
- `decide()` 在没有 `decision.enabled` 时可以被调用（模型没装照旧返回 None），环境变量 `PERSONAI_DECISION_ENABLED=0` 仍能强制关闭。
- 管理页“行为”“执行”页不再显示被去掉的开关；“本地模型”与“工具权限”页移除，Gal 的三项在“系统 → Gal 陪玩”；“备用模型”区块不再有开关。
- 全量回归与前端构建通过。

## 补充：移除“工具权限”页（用户 2026-11-17 裁定）

去掉开关后，“系统 → 工具权限”只剩 Gal 插件附加的三项（插件开关、界面自动化、进程白名单），没装 Gal 时是空页。用户选择删掉这一页，三项改由 Gal 插件声明自己的页面“系统 → Gal 陪玩”（与 QQ 的“外部连接”相同的 0017 机制），装了 Gal 才出现。旧的 `permissions`、`capabilities` 链接改为打开“系统”分组；核心不写插件名（0017 验收要求）。`package_hooks.ExtraFields` 机制保留（没有调用方了，留给以后的插件），不在本次删除。

同日发现：用户机器上的 QQ、Gal 插件安装副本是 11-14 的，与 11-16（0017）之后的源码对不上，从当天 17:07 起每次启动都未载入（日志“文件与官方目录不符：package.py”“缺少文件：package.py”）。经用户同意，备份 `.personai/plugins/official` 后用随附插件包重新安装两者，安装结果与官方目录逐文件核对一致。

## 本次没有做的

- 不动保留项，也不把它们合并成一个总开关。
- 0019 的写文件 / 改文件工具按本记录不加开关，由“工作区可写”权限档管。
- 旧配置里的废弃键不清理（见“兼容”）。

## 证据

| 层级 | 记录与限制 |
| --- | --- |
| 契约证据 | 无 CI 业务测试 |
| 本地验证记录 | 2026-11-17，基线 `3d1726d` 加本批改动：`tools/run_tests.py` 全量 217 模块 2967 例通过（删去 `test_tools_self_config.py`，其中语音确认判定移到 `test_voice_confirm.py`）；装配快照基线重写后逐例对比：桌宠、桌面、任务三类多出 `web_fetch`、`learn_skill`、四个定时任务工具，QQ 主人、好友、群聊 9 个场景的工具名单不变；前端 `npm --prefix ui run build` 通过，`src/admin` 与 `src/lib` 24 个文件 170 例通过；`tools/check.py` 通过；官方插件目录随 `plugins/qq` 两处文案更新重新生成 |
| 外部核对 | DSH 本地副本 `packages/bundle/base/cordis.patch.yml`（0.1.6-alpha.1，未联网核对上游）；Pi 的 README 与 settings.md（2026-11-17 搜索结果，未逐行读源码） |
| 用户机器配置 | 2026-11-17 只读：`tools.webAccess/learnSkill/schedule/selfConfig/shell/uiAutomation.enabled`、`decision.enabled`、`modelFallback.enabled` 均为 `true` |
| 真机验收 | 2026-11-17，用户机器：重启后看过管理页“工具权限”“模型配置”并试联网搜索，用户确认“没啥问题” |
