# 0014：官方插件包的安装与卸载

状态：提议，未实现。日期：2026-11-13。核对代码基线：`c65630d`。
来源：用户 2026-11-13 对照 DSH 的插件形式（npm 包、`apply(ctx)`、插件管理与发现页）后，要求 QQ、Gal 像 DSH 社区插件那样能单独安装和删除。本记录是 [0013](0013-first-party-optional-plugins.md) 第 6 条“分发方式”中的方案 B。
与 [0001](0001-modular-monolith.md)、[0008](0008-windows-sandboxed-plugin-execution.md) 的关系：只开放**官方**插件包的运行时安装；第三方可执行插件（A7b）仍等 0008 的隔离后端通过开放执行验收。

## DSH 的做法（核对源码）

核对的是本机 `deepseek-harness` 源码副本，版本 0.2.2-rc.2，未联网核对上游。

| 方面 | DSH | 出处 |
| --- | --- | --- |
| 插件形式 | npm 包，`main` 指向编译后的 JS；入口 `apply(ctx)` 用 `ctx.tools.register`、`ctx.inject` 等登记工具、服务、渠道与界面，停用时由宿主回收 | `packages/boot/plugin-market/src/tools.ts` 第 66 行 |
| 可管理单位 | 组合包：`package.json` 的 `dsh.bundle.patch` 指向 `cordis.patch.yml`，列出组合包里的插件条目及启用条件 | `packages/experimental/plugin-market-bundle` |
| 安装、卸载 | 调用 pnpm 装进 profile；启停只改 patch 里的 `disabled`；卸载先撤下运行中的插件再 `pnpm remove`；失败时恢复 `package.json` 与锁文件 | `packages/boot/plugin-manager/README.zh.md` |
| 官方插件 | 随程序发布离线目录，安装目标固定为 `包名@当前 DSH 版本`，版本跟随主程序，不列出其他版本 | `plugin-manager/src/official-install-target.ts` |
| 第三方 | 用户自行添加的索引（默认不连任何索引），条目来自 npm 注册表或锁定到完整提交号的 Git | `packages/boot/plugin-market/README.zh.md` |
| 信任 | 插件代码在宿主进程内运行，不受工作区沙箱限制；README 写明“索引没有签名”，实际安装内容以包本身为准；依赖的安装脚本需单独批准 | 同上两份 README |

## 问题

0013 第一阶段之后，核心在 QQ、Gal 缺失时照常运行，但它们的代码仍随主程序一起打包，用户不能单独装、删。差距有三处：

1. **没有包**：QQ 的 17 个模块（约 3500 行）分散在 `channels/`、`services/`、`tools/`、`admin/`、`plugins/builtins/` 五个目录；Gal 在 `automation/`（约 2400 行）。没有一个能单独拿走的单位。
2. **核心按模块路径找 QQ**：`plugin_host_service`、`turn_assembly`、`admin/api.py`、`admin/config.py`、`agent/api.py`、`prompt_builder` 六处写着 QQ 的模块路径。代码换了位置，这六处都会失效。
3. **没有安装通道**：现有插件市场（`plugins/marketplace.py`）只装 MCP 工具插件，按设计在子进程运行，不能装进程内插件。

## 决定

### 1. 两种包，两条路

| | 官方插件包（本记录） | 第三方插件（不变） |
| --- | --- | --- |
| 谁发布 | 本项目，随版本发布 | 任何人 |
| 运行位置 | 主进程内，与现在的 QQ、Gal 相同 | 子进程（MCP stdio，0008 隔离） |
| 来源 | 只认随主程序发布的官方目录 | 用户添加的插件源 |
| 核对 | 目录里的 SHA-256 与包内清单，三者一致才装 | 现有规则 |

进程内的代码等同于主程序本身，所以只装主程序自己声明的包。第三方进程内插件不在本记录。

### 2. 包的格式

一个官方插件包是一个 zip，根目录有 `plugin.json` 和一个 Python 包目录：

```
personai-qq-0.3.0.zip
├── plugin.json
└── personai_plugin_qq/
    ├── __init__.py        # 导出 MANIFEST 与插件类（start / stop）
    ├── channel.py ...     # 原 channels/qq_*.py 等
    └── ...
```

`plugin.json` 写明：插件 ID（`builtin.qq`）、版本（等于主程序版本）、入口（`personai_plugin_qq:QQPlugin`）、需要的主程序版本、包内文件清单及各自的 SHA-256。

- 不用 wheel：wheel 安装要 pip，便携包里没有；zip 解压即可导入，和现有 MCP 包的检查代码（`plugins/package.py`：路径安全、大小上限、拒绝符号链接）可以复用。
- 第三方依赖**随主程序带**，包里只有本项目的代码，安装不需要 pip，也不改动主程序的依赖。QQ 用到的 `websockets`、`httpx`、`fastapi`、`pydantic`、`starlette` 是主程序的核心依赖；表情库用到的 `pillow` 只在 `vision`、`automation` 可选依赖里，所以“打包时带上 pillow”是提供 QQ 官方包的前提（第 7 条第 3 步核对）。Gal 的 `mss`、`pillow`、`rapidocr`、`onnxruntime` 在 `automation` 可选依赖里，其中 OCR 与屏幕感知共用。主程序构建时没带某个插件需要的依赖，官方目录就不对它提供该插件，管理页说明原因。

### 3. 官方目录与版本

- 主程序随附一份官方目录（JSON），列出每个官方插件的 ID、名称、说明、下载地址、包的 SHA-256。和 DSH 一样，版本**固定为当前主程序版本**，不提供其他版本。
- 下载地址指向本项目发布页的附件。目录随主程序更新；用户不能添加别的官方源。
- 主程序升级后，已安装的官方插件版本不再匹配，启动时不加载，管理页提示“需要更新到 x.y.z”，一键按新目录重装。

### 4. 安装、启停、卸载

| 操作 | 做什么 | 失败时 |
| --- | --- | --- |
| 安装 | 下载 → 核对 SHA-256 → 按 `plugins/package.py` 的规则检查 zip → 核对清单里的 ID、版本、文件摘要 → 解压到数据目录 `plugins/official/<id>/`（先解到临时目录再整体改名） | 删除临时目录，不留半装状态 |
| 启用 / 停用 | 沿用现在的开关（QQ 设置的启用、`plugins.gal.enabled`）与 0013 的登记、撤回 | 同 0013 |
| 卸载 | 先停用并等待撤回完成（QQ 沿用 0012 撤权）→ 删除 `plugins/official/<id>/` → 下次启动不再加载 | 停不下来则不删，提示重启后再卸载 |
| 删除数据 | 单独的按钮，删除前列出将删除的文件（QQ 的 `qq-channel.json`、`qq-channel.db`、表情库；会话与记忆**不删**，见 0013 第 2 条） | — |

Python 卸不掉已导入的模块：停用立即生效（工具与渠道撤回），文件删除后**重启才完全离开进程**。管理页照实显示“已卸载，重启后生效”。

### 5. 加载

- 启动时，插件服务扫描 `plugins/official/*/plugin.json`，只加载**官方目录里登记过、版本与主程序一致、文件摘要全部匹配**的包；把包目录加入导入路径后按入口导入。任一项不符就跳过并在诊断里写明原因。
- 源码运行与开发时，QQ、Gal 的源码仍在仓库里，按现在的方式加载；打包时可选择不带（0013 方案 A），用户再从管理页安装。

### 6. 核心不再按路径找 QQ

第 2 条“问题”里的六处改为通过插件登记，代码搬家后核心不受影响：

| 位置 | 改为 |
| --- | --- |
| `plugin_host_service` 按名字导入 QQ 插件 | 由第 5 条的加载器提供插件对象 |
| `turn_assembly.BUILTIN_ASSEMBLERS` | QQ 插件启动时登记装配器（`PluginContext.contribute_channel` 增加装配器）；QQ 会话在插件未运行时仍按 0013 被拒，装配不到时报错而不是回落默认 |
| `admin/api.py` 的表情路由、`agent/api.py` 的上传限额 | 插件登记管理接口路由与上传限额；未运行时路由不存在 |
| `admin/config.py` 的 QQ 设置页 | 插件登记设置分区的读写函数 |
| `prompt_builder` 读取好友工具名单 | 插件登记提示词需要的设置读取；未运行时按 0013 已有的降级处理 |

### 7. 顺序（每步单独提交）

1. 六处改为登记（第 6 条），行为不变，QQ 仍在原位置。
2. QQ、Gal 的代码搬进各自的包目录（`personai_plugin_qq/`、`personai_plugin_gal/`，仍在仓库内），核心对它们没有任何导入。本地测试同步改导入路径。
3. 打包脚本生成两个 zip 与官方目录；构建时可选择主程序是否带它们。目录只列出本次构建带齐了依赖的插件（QQ 需要 `pillow`，Gal 需要 `automation` 的依赖）。
4. 管理页“插件”增加“官方插件”分组：安装、更新、卸载、删除数据。
5. 验收（下节）。

## 验收方法

| 项目 | 验收 | 反向对照 |
| --- | --- | --- |
| 只装官方包 | 目录外的 ID、版本不符、SHA-256 不符、文件摘要不符、zip 含路径穿越或符号链接，各自拒绝且不留文件 | 去掉任一核对，对应用例失败 |
| 安装后可用 | 不带 QQ 的主程序装上 QQ 包后，启用、收发、0010 / 0012 规则与现在相同（沿用现有 QQ 测试，导入路径换成包） | — |
| 卸载 | 卸载后工具与渠道撤回，重启后不再加载；QQ 会话按 0013 被拒，会话与记忆仍在 | 卸载时不停用，测试失败 |
| 升级 | 主程序版本变化后旧包不加载，提示更新；按新目录重装后恢复 | 不核对版本，测试失败 |
| 核心独立 | 0013 的 `test_core_without_optional_plugins` 继续通过，且核心源码里没有 QQ、Gal 的模块路径（静态检查） | 加回任一路径，检查失败 |

## 备选

- **照搬 DSH：pip / wheel 安装到主程序环境**：不采用。便携包里没有 pip；装进主程序环境会改动共享依赖，卸载也难干净。
- **第三方也能装进程内插件**：否决，理由同 0001、0008。DSH 自己也写明进程内插件不受沙箱限制、索引没有签名。
- **只做构建时选择（0013 方案 A）**：保留为打包选项，但不能满足“单独安装和删除”。
- **插件自带第三方依赖**：暂不采用。要在没有 pip 的环境装二进制依赖（`onnxruntime`、`PIL`），复杂度与风险都高；改为由主程序按构建选项带齐，缺少时不提供该插件（第 2 条）。

## 后果

- QQ、Gal 可以在管理页单独安装、卸载；源码仓库里它们仍在，只是换成独立包目录。
- 官方插件版本与主程序绑定，主程序升级后要重装一次插件。
- 进程内插件的信任边界不变：只有本项目发布的包。
- 打包与发布多出两个附件和一份目录，发布流程要同步更新摘要。

## 证据

| 层级 | 记录 |
| --- | --- |
| CI 契约证据 | 无 |
| 本地验证记录 | 本记录只做设计，未改代码。2026-11-13 在 `c65630d` 上核对：QQ 代码 17 个文件约 3500 行，第三方依赖为 `websockets`、`httpx`、`fastapi`、`pydantic`、`starlette`（核心依赖）与 `pillow`（仅 `vision`、`automation` 可选依赖，表情库用）；Gal 约 2400 行，依赖在 `automation` 可选依赖中；核心里写有 QQ 模块路径的文件 6 个；引用 QQ、Gal 模块路径的本地测试文件 33 个。DSH 部分见“DSH 的做法”的出处列 |
| 真机验收 | 不适用 |

相关：[0013 QQ 与 Gal 拆成可选的第一方插件](0013-first-party-optional-plugins.md)、[0001 模块化单体与扩展边界](0001-modular-monolith.md)、[0008 Windows 受限进程执行后端](0008-windows-sandboxed-plugin-execution.md)、[插件（MCP 工具）](../plugins.md)、[服务插件宿主](../service-plugins.md)。
