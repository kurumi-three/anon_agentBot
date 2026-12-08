# 0017：官方插件声明自己的后台页面（A6 第一步）

状态：已实现。日期：2026-11-16。核对代码基线：`b8ee241`。
来源：用户 2026-11-16 问 A4–A7 能不能动；对照 [0001](0001-modular-monolith.md) 的解冻判据只读核对后，只有 A6 有真实调用方，用户裁定先做 A6。

2026-12-07 更新：社区插件可声明由宿主渲染的[专属设置页](../plugins.md#社区设置页)。以下冻结记录描述第一阶段。官方注册协议与社区清单分别校验，社区页只读取自身配置与状态。

## 解冻依据

0001 要求解冻时能指出真实扩展调用点或至少两个调用方。0013/0014 把 QQ 和 Gal 拆成了可安装、可卸载的官方插件包，但它们的界面还写在核心后台里（2026-11-16 在 `b8ee241` 上只读核对）：

| 写死的位置 | 内容 |
| --- | --- |
| `ui/src/admin/navigation.ts` | 「系统 → 外部连接」固定指向 `qq` 页，插件没装也列出 |
| `ui/src/admin/AdminApp.tsx` | `qq` 页的标题与说明 |
| `ui/src/admin/ManagementPages.tsx` | `section === 'qq'` 时挂 QQ 表情库 |
| `ui/src/admin/ResourcePages.tsx` | 服务状态页固定一张「QQ 连接」卡片，读 `data.qq` |
| `personai/admin/management.py` | 诊断数据固定带 `qq: plugins.qq_status()` |
| `personai/admin/config.py` | 权限页里 Gal 的三个字段写在核心 `FIELDS`，另用 `PLUGIN_FIELDS` 在 Gal 缺席时隐藏 |

两个插件、六处写死，满足“至少两个调用方”。A6 其余部分（React 侧任意组件注入、空间窗口扩展、第三方插件的页面）仍冻结。

## DSH 的做法（本地源码副本 0.2.2-rc.2，未联网核对上游）

插件包在 `package.json` 里声明 `dsh.client`，宿主扫描后把插件的浏览器端代码组成启动图注入页面（`packages/client/modules/src/index.ts`）；界面扩展点是类型化的插槽表 `SlotMap`，插件按插槽登记组件（`packages/client/ui-slots/src/index.ts`）。也就是插件**带着自己的前端代码**。

本项目不照搬这一点：后台页面的 CSP 是 `script-src 'self'`，官方插件包只含经目录校验的 `.py` 文件（0014），把插件的 JS 注入后台既要放宽 CSP，又要给前端代码另建一套校验。第一步只开放**声明式**页面：插件声明页面放在哪、标题是什么、用哪些通用面板，界面由核心前端渲染。

## 决定

### 1. 插件声明页面，核心渲染

插件包在 `package_hooks.register_page(AdminPage(...))` 登记后台页面，随已安装的包登记（与设置分区、管理接口同一规则：插件停用、连接失败时页面仍在，便于改回来；卸载后重启即消失）。

```
AdminPage(
  id='qq',                 # 页面 id，也是 ?page= 的值；不能与核心页面重名
  owner='builtin.qq',      # 归属插件
  group='system',          # 放在哪个导航分组；只能是核心已有的分组
  label='外部连接',          # 导航文字
  title, description,      # 页面标题与说明
  settings='qq',           # 用哪个设置分区（同一插件登记的）
  panels=('qq-emoji',),    # 页面下方挂的面板，只能是核心认识的面板名
  status_keys={...},       # 状态码 → 说明文字（诊断卡和设置页共用）
)
```

- 页面只能放进核心已有的导航分组；id 与核心页面或别的插件页面重名时拒绝登记。
- `panels` 只认核心前端已有的面板名。QQ 表情库的 React 组件仍随前端构建（0013 第一阶段的做法），但只在 QQ 包登记了 `qq-emoji` 面板时出现。插件不能提供任意组件。
- 前端从 `GET /api/v1/admin/pages` 取插件页面列表，并入导航与页面路由；后台打开时取一次，安装、卸载插件后按 0014 重启生效。

### 2. 状态卡片也由插件提供

诊断页的「QQ 连接」卡片改为通用的「插件状态」：插件包可登记 `status()`，返回 `{state, error, details}`；诊断数据改为 `pluginCards: [{owner, title, status, page}]`，前端逐张渲染，卡片带“去设置”链接指向插件页面。`status_keys` 把插件自己的错误码（如 QQ 的 `unreachable`）翻成文字，核心前端不再写 QQ 的错误文案。

2026-12-07 扩展健康声明。`AdminPage.health(status)` 是无网络调用的可选投影，返回 `state`、`incidentKey`、`severity`、`message` 和 `immediate`。状态使用 `healthy / failed / unknown / inactive`。故障文案及健康判定归插件所有，核心把动作固定到该插件已登记的页面，输出 `actionPage`。

`ApplicationPluginService` 持有健康采样服务，每 5 秒读取声明。普通连接故障从首次失败计时，30 秒后仍采到失败才确认。明确的登录或配置错误可声明立即确认。只有连续健康采样达到 15 秒才通知恢复。未知状态保留已有故障并标记过期，停用或卸载撤回故障。通知和最近 32 条恢复记录保存在当前进程内。

### 3. 权限页里的插件字段

Gal 的三个权限字段从核心 `FIELDS['permissions']` 移到 Gal 包登记的“附加字段”：`register_fields('permissions', owner, fields, after_save)`。权限页在插件已载入时把这些字段接在核心字段后面；插件缺席时字段不出现，保存权限页也不会改动它们的已存值（沿用 0014 评审修复的规则）。`PLUGIN_FIELDS` 删除。

### 4. 不做什么

- 不在后台注入插件的 JS 或 CSS；不放宽 CSP。
- 不开放桌宠空间（Qt WebChannel 那一侧）的扩展点。
- 第三方插件（`plugins/manager.py` 管理的 MCP / 子进程插件）不能登记页面：`register_page` 只接受官方目录里的插件。第三方页面属于 A7b 之后的事。
- 不改 QQ、Gal 页面的实际内容和交互。

## 验收

| 检查 | 方法 | 应当失败的改法 |
| --- | --- | --- |
| 插件缺席时页面消失 | 后台测试：QQ 包未载入时 `/admin/pages` 不含 `qq`，`/config/qq` 报“未安装”；前端导航不列出 | 恢复导航里写死的 `qq` 项 |
| 插件在时页面出现在声明的分组 | 前端测试：导航合并插件页面，`?page=qq` 能打开，表情库面板出现 | 合并时丢掉 `panels` |
| 不能占用核心页面或未知分组 | 后台测试：登记 `id='settings'` 或 `group='nowhere'` 被拒绝 | 去掉重名检查 |
| 只认已知面板 | 前端测试：未知面板名不渲染任何东西 | 按名字动态取组件 |
| 诊断卡来自插件 | 后台测试：诊断数据无 `qq` 字段，有 `pluginCards`；QQ 缺席时没有 QQ 卡 | 恢复 `qq: plugins.qq_status()` |
| Gal 字段跟着 Gal | 后台测试：Gal 缺席时权限页无这三项、保存权限页不改动已存值；Gal 在时三项出现在核心字段之后 | 把字段放回核心 `FIELDS` |
| 核心不再写死插件 | 静态检查：`ui/src/admin` 与 `personai/admin` 除 QQ 表情库面板组件外不出现 `'qq'`、`builtin.gal` 等字面量 | 加回任一处写死 |

剩余限制：QQ 表情库组件仍随核心前端构建；记忆召回页、用量页里把 `qq` 渠道显示成「QQ」的文字映射属于渠道名显示，不是插件页面，本记录不处理。
