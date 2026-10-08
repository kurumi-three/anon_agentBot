# 对话循环与 TUI 代理（设计定稿）

> 状态：**设计定稿；TUI 界面骨架已落地**（2026-10-05 设计，2026-10-08 实施第 6 节）。
> 适用范围：harness 模块的对话层 —— turn / step 循环、事件与 projection、proxy 与内置 TUI。
> 第 6 节的界面部分已是实现说明（含键位与坑的落地情况），第 2~5 节仍是待实现的规约；
> 落地顺序见第 9 节「分期路线」。

## 1. 结论速览

| 议题 | 定稿 |
| --- | --- |
| 层次模型 | **turn / step 两层**：turn 是用户可见、可持久化、可幂等、可取消的单位；step 是一次模型调用 + 它请求的全部工具执行 |
| step 驱动力 | **本条消息有没有 tool call**（ReAct），不是 todo、不是任何计划器 |
| turn 结束判据 | 也是数据：本步给出了结束结论 **且** 输入队列里没有待办输入 |
| 状态载体 | 内存只存循环指针；**唯一事实源是 append-only 事件日志**，其余全部是 projection |
| 事件顺序 | **先落 SessionStore，再分发给订阅者**（顺序反了，恢复出的历史与 UI 会不一致） |
| todo | **推迟到 P3，默认关闭**；只以"普通工具 + 一个 projection"的形式存在，循环不为它改一行 |
| 对话循环落点 | 实现在 `harness-core`（P1 不上 `harness-api` 契约）；数据契约才进 api |
| proxy 的职责 | **每个 proxy 自行装配依赖、自行驱动 agent**；proxy 之间不共享装配代码 |
| 内置启动方式 | **只保留 `tui`**，`console` 删除 |
| TUI 形态 | **全屏 TUI（ratatui），两栏布局**（左：对话 + 输入，右：信息栏）；reasoning 默认折叠 |
| 与 `harness-api` 的关系 | P1 不动 `ABI_VERSION`、不动 `Proxy` 签名、不动 `HostApi` 字段 |

## 2. 层次模型：turn / step

### 2.1 定义

```
turn ── 用户提交一次输入引发的全部活动；对外是持久化 / 幂等 / 取消 / 计费的单位
  └─ step ── 一次模型调用，加上模型在这条消息里请求的全部工具执行
```

- **turn 的持久化语义沿用主模块**：`personai/agent/sessions.py` 的 `agent_turns`（`client_submit_id` 幂等去重、`started_at` / `completed_at`）已经验证过这套语义，harness 直接对齐，不另起一套命名。
- **step 是 harness 内部概念**，不对外暴露成持久化实体；它只在事件流与状态栏里可见。

### 2.2 判据都是数据，不是信号

这是本次设计最重要的一条纪律（取自 DeepSeek Harness）：

| 判据 | 依据 | 出处 |
| --- | --- | --- |
| 这一步是否结束 | 模型这条消息里**没有 tool call** → 完成；有 tool call → 轮内继续下一步 | DSH `packages/core/agent-loop/src/agent.ts:533` |
| 这一轮是否结束 | 本步给出了结束结论 **且** `inbox.next_step` 为空 | DSH `agent.ts:359-363` |
| "提前收尾" | 工具结果上的 `concludesTurn` 字段——仍然是数据，不靠钩子顺序 | DSH `tool-calls.ts:157-158` |

不引入任何"模型侧的 finish 信号"，也不靠钩子调用顺序表达结束。

### 2.3 循环骨架

```text
kick()                          // 队列里还有输入就再开一轮
  while turn():
      append turn/start
      loop:                     // 轮内 step 循环
          decision = pre_step() // 认领输入 + 组装消息；可被否决 → Blocked
          append step/start
          outcome = step()
          append step/end
          if outcome 已给出结论 且 inbox.next_step 为空:
              turn_stopping 钩子  // 被动观察；想续轮就用 steer 写数据
          if outcome 已给出结论 且 inbox.next_step 为空: break
      append turn/end { reason }
      return inbox 是否还有待办输入

step():
  组装请求 → 流式收完整条消息 → settle 成 assistant/message
  若命中输出上限            → MaxTokens（粘性）
  若没有 tool call          → Completed
  执行全部工具 → 全部结果回填 → 有条目要求收尾 ? Completed : Continue
```

### 2.4 终止路径全集

写实现时按这张表逐条落实，不要漏：

| 原因 | 触发 |
| --- | --- |
| `Completed` | 模型不再调用工具，或工具结果要求收尾 |
| `MaxTokens` | 任一步命中输出上限。**粘性**：后续正常结束的步不得把它降级 |
| `Blocked` | `pre_step` 否决（权限、门禁） |
| `Aborted` | 用户 / 父级 / 钩子 / 释放。取消发生在工具执行中时，未派发的调用回填合成错误结果 |
| `Failed` | 任何抛出。插件失败只关轮，不关循环 |
| `Interrupted` | 崩溃修复：恢复时为未闭合的末轮补写结束事件，**从不实时发出** |
| `BudgetExhausted` | 步数 / token / 墙钟超限（见 2.5） |

工具被拒**不终止** turn，只作为带反馈的结果回到模型。

### 2.5 预算（不学 DSH 的缺失）

DSH 全仓没有 `maxSteps` / `stepLimit` / `turnBudget`，README 自认 "No built-in turn budget"。产品级 harness 不能这样：

| 预算 | 建议默认 | 依据 |
| --- | --- | --- |
| 每轮 step 上限 | 24 | OpenHands `MAX_ITERATIONS=100`、LangGraph `recursion_limit=1000`，取小值起步 |
| 每轮 token 上限 | 由模型配置给 | Claude Code `--max-budget-usd` 同思路 |
| 墙钟 | 可选 | 长任务场景 |

超限的收尾体验照主模块 `personai/tools/loop.py` 已验证的做法：**耗尽预算后不带工具再问一次**，让模型产出最终答复，而不是抛异常走人。

## 3. 状态载体：事件日志 + projection

### 3.1 三层

```
内存    Phase { turn, step, abort }            ← 只有循环指针，不存业务状态
事实源  SessionEvent 追加流（append-only）      ← 崩溃重放、fork、UI 重建的唯一依据
投影    turnBoundary / inbox / usage / outline  ← 从事件折叠出来的派生状态
```

内存里不放消息列表——消息列表也是 projection（DSH 的 `session.deriveMessages()`）。

事件日志落在数据目录 `~/.harness` 下（见 [harness 模块](harness.md) 的「数据目录」一节）。
P1 只落地了根目录与清单文件 `harness.json`（数据格式版本声明），
会话文件的具体布局随 P1 的实现一起定。

### 3.2 P1 的最小事件集

| 事件 | 载荷 |
| --- | --- |
| `turn/start` | `turn` |
| `step/start` | `turn`、`step` |
| `user/message` | 正文 |
| `assistant/message` | 正文、推理内容、tool calls、流式分片标记、用量 |
| `tool/result` | 调用 id、工具名、结果、是否错误 |
| `step/end` | `turn`、`step`、`StepOutcome` |
| `turn/end` | `turn`、`TurnEndReason`、用量汇总 |

P3 追加 `todo/write`；P4 追加压缩区间事件。事件 schema 一旦定下就难改，**P1 就要把"载荷里带上 turn/step 定位"这点定死**，否则将来无法按轮裁剪与重放。

### 3.3 输入队列（inbox）也是事件

`inbox` 有三个投递目标，语义与 DSH 一致：

| 通道 | 生效时机 | 是否唤醒循环 | 用途 |
| --- | --- | --- | --- |
| `followup` | 下一轮 | 是 | 用户新提问（TUI 空闲时回车） |
| `steer` | 下一步 | 是 | 用户中途插话、`turn_stopping` 钩子想续一步 |
| `inject` | 下一步 | 否 | 钩子补充上下文（如压缩结果） |

`followup` / `steer` / `inject` 全部落成事件，天然耐久：崩溃恢复后队列不会丢。

### 3.4 顺序铁律

```
事件产生 → SessionStore 追加（先）→ fan-out 给订阅者（后）
```

反过来的话，UI 显示过的内容可能不在事实源里，恢复时会出现"用户见过但历史里没有"的消息。

## 4. agent 模块结构

### 4.1 落点

| 内容 | 落点 |
| --- | --- |
| `Turn` / `Step` / `StepOutcome` / `TurnEndReason` / `SessionEvent` / `InboxTarget` / `AbortCause` | `harness-api::agent`（**数据契约**，`agent/mod.rs` 已有占位） |
| 循环实现、事件日志、projection、内置钩子 | `harness-core`（新增 `agent/` 模块） |
| `AgentHandle` 这类**可驱动对话的 trait** | **P1 不上 api**。将来真出现"插件提供的 proxy 要驱动对话"时再作为纯加法引入 |

理由：api 的既有纪律是"只放两侧共享的东西"；契约一旦上 api 就是跨 dylib 承诺，而对话层现在是变化最快的部分。

### 4.2 命名：`loop` 是 Rust 保留字

`mod loop;` 是编译错误，目录也不能叫 `loop/`。建议：

```text
harness-core/src/agent/
  mod.rs       装配与对外入口（Agent 的构造、kick 的启动、输入投递）
  react.rs     唯一一份控制循环：kick / turn / step 的调度   ← 对应 DSH 的 agent-loop
  turn.rs      轮边界与 TurnEndReason 结算
  step.rs      单步：流式 → settle → 工具执行 → StepOutcome
  event.rs     SessionEvent 定义 + projection 折叠
```

### 4.3 依赖注入，不用全局 `service::get`

agent 需要 provider、工具表、SessionStore、压缩器、时钟，这些在**构造时注入**（DSH 的 `AgentDeps` 形状），循环内部不出现注册表调用。三个理由：

1. 不同 proxy 可以各自装配（真实 provider vs 测试假 provider）；
2. 符合"宿主不提供业务服务、服务由插件提供"——provider 是插件服务，由装配者从表里取出后注入；
3. 单测循环不需要起插件进程。

## 5. proxy 架构

### 5.1 决策：每个 proxy 自行装配并自行驱动

定稿：**每个 proxy 的内部自行实现 agent 相关的调用和逻辑**，包括从 service 表取依赖、读配置、构造 agent。proxy 之间**不共享装配代码**。

```text
Proxy::start(&self)                  ← 签名保持无参，ABI 不动
  └─ tui 内部：取服务 → 读配置 → 构造 agent → 跑事件循环
                → 用户输入投递给 agent → 订阅事件并渲染
```

这条决定顺便解决了上一轮的矛盾：因为装配在 proxy 内部完成，就不需要把 `AgentHandle` 塞进 `Proxy::start` 的参数（那会迫使 core 类型出现在 api 签名里，等于把最大的接口面冻结在 `ABI_VERSION = 2`）。

**代价与缓解**：装配重复意味着"provider 选择、密钥来源、数据目录"可能在不同 proxy 之间不一致。缓解方式不是共享代码，而是**约定一份装配清单**，每个 proxy 按清单自查：

| 次序 | 步骤 | 要求 |
| --- | --- | --- |
| 1 | 取 `ModelProvider` | 从 service 表取（插件提供）。取不到 → 明确报错并退出，不 panic |
| 2 | 读配置 | 模型名、API Key（环境变量）、数据目录；缺失时给出可操作的提示 |
| 3 | 构造工具表 | 同样来自 service 表；空表合法 |
| 4 | 构造 SessionStore | 数据目录下的事件日志文件 |
| 5 | 构造 agent 并 `kick` | 事件订阅必须在 kick 之前挂好，否则会丢前几步的输出 |

### 5.2 内置启动方式只留 tui（已实施）

- `harness-core/src/proxy/console.rs` 已删除，内置代理只剩 `tui`，由 `main.rs` 直接注册
  （`proxy::register(&proxy::tui::TUI)`，实测输出 `["tui"]`）；
- 文件分工改为：`mod.rs`（门面）/ `registry.rs`（表）/ `key.rs`（名字归一化）/
  `tui/`（实现，含 `render.rs` / `terminal.rs` 等，见 6.2），详见 [harness 模块](harness.md) 的「启动代理」一节。

**proxy 身份随之收敛**：启动方式是全局唯一的，所以落表时把完整身份归一化成**名字**
（`harness:tui` 与 `hello:tui` 都是 `tui`），同名后注册者覆盖并记一条警告；
`priority` 从 proxy 通道移除，`HostApi::get_proxy` 删除（插件只注册、不查找）。

**这条机制并未空转**：插件仍可注册新的启动方式或接替内置 —— 已实测
`proxy 覆盖注册：tui（hello:tui 覆盖了 harness:tui）`，随后 `get("tui")` 取到的是插件的实现。

### 5.3 启动顺序（决定启动日志能不能被看到）

```text
main():
  1. 打印启动信息                        ← 普通屏幕
  2. 注册内置 proxy（tui）
  3. 加载插件（生命周期日志走 stdout）    ← 普通屏幕，用户看得到
  4. 取 proxy::get("tui")
  5. tui.start()：装配 → 切 alternate screen → 进入事件循环
```

插件加载发生在切屏**之前**，所以插件生命周期日志不会被 TUI 吞掉。进 TUI 之后的日志一律走文件 + 事件（见 6.3）。

## 6. 内置 TUI 代理

### 6.1 形态与布局

全屏 TUI（ratatui）。**布局定稿为两栏**（2026-10-08 按实际使用调整，初版是单栏）：

```text
  提示 （占位）对话记录区：agent 接线后由事件日志投影渲染   ╭ 信息 ────────────────╮
                                                           │ 信息栏               │
  你   用户消息占位：用于检查左栏排版与滚动〔整行铺底色〕   │                      │
                                                           │ （占位）内容待设计。 │
  助手 助手消息占位：这里是助手正文的展示位置               │                      │
                                                           │                      │
╭ 输入 ──────────────────────────────────────────────────╮ │                      │
│ 你好 world                                             │ │                      │
│                                                        │ │                      │
│                                                        │ │                      │
╰── Enter 发送 · Alt+Enter 换行 · Esc 清空 · Ctrl+C 退出 ╯ ╰──────────────────────╯
```

- **左栏（约 70% 宽）上下两段**：上为对话记录（消息块 + 将来的工具块，可滚动），
  下为输入框（默认 3 行内容，随内容长高，上限 8 行，超出部分在框内尾随滚动）；
- **右栏**为信息栏：位置已定（会话 / 模型 / 用量 / 工具等将来放这里），
  当前是**纯文本占位**，等实际设计落地后只换内容、不动布局；
- **内容区无边框**（靠底色与留白分区）：消息**色块**左右各内缩一格，对齐"输入框边框以内"的区域，
  **文字**再与输入框文字左对齐（两级对齐各归其位）；输入框与信息栏保留圆角边框；
  面板间留 1 列 / 1 行间隙，内容与面板边缘留 1 格左右边距；
  用户消息块**整行铺底色**（色块左右各内缩一格，对齐输入框边框以内）、输入框整体带底色。
  各面板边框与底色都是 `render.rs` 顶部常量，细节见 [harness 模块](harness.md) 的「观感调节点」。

初版单栏里的"状态栏"并入输入框底边的快捷键提示：全屏空间宝贵，把状态与提示放在同一行更省地方。

### 6.2 状态模型：reducer + 纯渲染

全屏与行式的本质差异：**渲染不是"打印一行"，而是维护一个可重新渲染的状态机**。

```text
SessionEvent ──▶ AppState（消息列表 / 工具块 / 状态栏 / 折叠位图）
AppState     ──▶ Frame（纯函数）
                     ▲
KeyEvent     ──▶ Action ──▶ agent.followup / steer / cancel
```

```text
harness-core/src/proxy/tui/
  mod.rs       TuiProxy: impl Proxy —— 装配 → 事件循环 → 退出恢复终端
  terminal.rs  终端生命周期：备用屏 + raw mode + Drop / panic 双兜底
  app.rs       AppState + reducer（Action → AppState）
  render.rs    AppState → Frame（两栏布局；滚动偏移的收敛也在这里）
  editor.rs    多行输入编辑器（文本、光标、视觉行）
  input.rs     KeyEvent → Action
  wrap.rs      按显示宽度折行的公共算法（编辑器与 render 共用）
  debug.rs     HARNESS_TUI_DEBUG=1 时的事件日志（排查"按键到没到"）
```

两个红利：

1. `reducer` 与 `render` 都是纯函数 → 可单测，不需要 pty（契合仓库 124 个测试文件的文化）；
2. P2 做恢复时，把 JSONL 事件喂进同一个 reducer 就能重建整屏，不需要第二套历史渲染代码。

**折行只有一份实现**：编辑器算光标列、渲染算正文换行，都用 `wrap.rs`
（按 `unicode-width` 的显示宽度硬断，CJK 占两列）。这一条是实测逼出来的 ——
中文按字节或按字符数折行都会挤破边框。

### 6.3 六个必须处理的坑

| # | 坑 | 处理 | 落地情况（2026-10-08） |
| --- | --- | --- | --- |
| 1 | **raw mode 下 Ctrl+C 不再是 SIGINT**，只当普通按键 | 自己映射为"运行中 → cancel(User)；空闲 → 退出"。忘了处理，用户按 Ctrl+C 会毫无反应 | **已处理**（`input.rs` 映射为退出；`cancel` 待接线 agent） |
| 2 | 终端恢复 | alternate screen + raw mode 必须在正常退出、`panic`、异常路径都恢复（`Drop` guard + 自定义 panic hook），否则花屏、光标消失 | **已处理**（`terminal.rs`：`Drop` + 幂等 `restore_screen()`，panic hook 走同一条路） |
| 3 | **日志不能再 `println!`** | 现有 `harness-core/src/host.rs` 有 5 处、`main.rs` 有 10 处 `println!`（含 `host_log` 与两张表的注册回显）。进 TUI 后必须改为**写文件（`harness.log`）+ 转成 UI 事件**。这是选全屏后唯一需要改动的既有代码 | **未做**：切屏前的日志照旧走 stdout（用户看得见），TUI 内部自身不打印。等接线 agent 时统一改造 |
| 4 | 渲染合帧 | ratatui 每帧全量重绘；每个 delta 都 draw 会卡。需要 16–33ms 合并 + 只渲染可见区。主模块路线图里"流式回复合帧（消 O(n²) setText）"是同一个坑 | **已处理**：按需重绘 + 同批事件先吃完再画一帧 |
| 5 | 滚动与自动跟随冲突 | 用户 PgUp 回看时，新 delta 不得把视图拽回底部：需要"跟随锁定"标志 + `↓ 新内容` 提示，`End` 恢复跟随 | **跟随锁定已实现**（上翻解除、回到底部自动恢复）；`↓ 新内容` 提示等有流式增量时再补 |
| 6 | 复制粘贴 | 开 mouse capture 后终端原生选择失效。**不开 mouse capture**（滚动用键盘），并提供 `/export` 导出对话——P2 有 JSONL 后几乎免费 | **已推翻并改做**：开了 mouse capture（换到鼠标点击定位 + 滚轮滚动，用户明确要求），代价用「多数终端的 `Shift`+拖拽」兜住；**中文输入改走 bracketed paste**（终端普遍不支持 IME 直送中文）。`/export` 仍属 P1 命令集 |

Windows：crossterm + ratatui 在 Windows Terminal 正常；旧 conhost 对 alternate screen / 真彩色支持有限，要有降级路径（不切屏、不上色）。主模块主战场是 Windows，这条不能忽略。
当前用户消息块与输入框用了真彩底色（`Color::Rgb`），旧终端下改 `render.rs` 的 `USER_BLOCK_BG` / `INPUT_BG` 为 `None` 即跟随终端背景；键位映射已过滤 `KeyEventKind::Release`（Windows 会成对上报按下/抬起）。

### 6.4 键盘映射

| 键 | 空闲 | 运行中 | 工具执行中 |
| --- | --- | --- | --- |
| Enter | `followup`（新 turn） | `steer` → 状态栏提示 `↳ 已排队，下一步生效` | 同样排队（步/工具边界消费） |
| Alt+Enter | 输入区换行 | 同 | 同 |
| Ctrl+C | 退出 | `cancel(User)` | `cancel`（未派发工具回填合成错误结果） |
| Esc | 清空输入 | 同 | 同 |
| ← → ↑ ↓ / Home / End | 输入框内移动光标（行首 / 行尾） | 同 | 同 |
| Ctrl+↑ / Ctrl+↓ / PgUp / PgDn | 对话区逐行 / 逐页回看（自动解除跟随） | 同 | 同 |
| Ctrl+End | 回底部 + 恢复跟随 | 同 | 同 |
| 鼠标左键 | 点击输入框 → 光标移到点击处 | 同 | 同 |
| 滚轮 | 对话区逐行滚动（自动解除跟随） | 同 | 同 |
| Ctrl+Shift+V | 粘贴整段文本（bracketed paste，中文进 TUI 的主要途径） | 同 | 同 |

**与初版的差异**（编辑手感优先，已实施）：`Home` / `End` 归输入框，滚动回底改用 `Ctrl+End`；
逐行回看改用 `Ctrl+↑` / `Ctrl+↓`（`↑` / `↓` 留给输入框光标）。运行中与工具执行中两列的
`cancel` / `steer` 语义要等接线 agent 才生效 —— 当前 `Enter` 只回占位响应。

**鼠标与粘贴是后加的**（2026-10-08 实跑后补）：初版刻意不开 mouse capture 以保留终端原生选择，
实际使用中发现两个问题 —— ① 用户会本能地点击输入框，没反应像是坏了；② **终端不支持 IME 直送中文**，
不开 bracketed paste 时粘贴只能退化成逐字符流。因此改为：开 mouse capture（点击定位 + 滚轮滚动）、
开 bracketed paste，终端原生选择由「多数终端的 `Shift`+拖拽」兜住。
翻案记录与排查手段见 [harness 模块](harness.md) 的「按键没反应怎么排查」。

**reasoning 默认折叠**：状态栏只显示 `⠋ 思考中…`，Ctrl+R 展开成对话区里一个可折叠块。thinking 模式的推理内容很长，实时全刷会淹没正文与工具输出。
`Ctrl+R` 与状态栏随 agent 接线一起实现 —— 当前没有可折叠的 reasoning 块。

最小命令集（P1）：`/quit`、`/cancel`、`/export`。

## 7. todo 的定位（P3，默认关闭）

### 7.1 为什么不让 todo 驱动 step

最初的想法是"基于 todo 实现 step"。本次调研后否决，理由：

1. **因果关系反了**：step 的驱动力是模型有没有吐 tool call。让 todo 驱动循环，会造成"每步强制读写清单"，简单对话被强行规划；
2. **没有先例**：主流 harness 的三条路线是"模型维护清单"（Claude Code `Task*` 四件套 / Codex `update_plan` / Roo / OpenHands `task_tracker`）、"模式约束代替清单"（Cline Plan/Act）、"干脆没有清单"（Aider / SWE-agent / Agents SDK）。**没有一家用 todo 产生 step**；
3. **"每步重新注入 todo" 无任何官方文档证实**，反向证据是 Claude Code 官方称较新模型无需书面清单；
4. DSH 的 todo 是本条最极端的反例：`todo/write` 是 log-only 事件（不在 surface 集合内），**从不回流模型上下文**，并在下一个 `turn/start` 时被清空——它只服务 UI。

### 7.2 那 todo 服务谁

| 服务对象 | 需要什么 | 是否必须回流上下文 |
| --- | --- | --- |
| 模型：抗漂移 | 计划出现在上下文显眼位置，且能扛过压缩 | 必须 |
| 用户 / UI：进度可见 | 结构化清单 + 状态机 | 不必 |
| 框架：校验与续步 | 状态约束、收工守卫 | 不必 |

P3 的定位：**默认关闭，仅任务模式启用**（日常对话 `kind=chat` 永不启用），服务对象是"模型抗漂移 + UI 进度"。

### 7.3 采用的形态：工具结果回显 + 旧快照遮蔽

不新增任何特殊注入通道：

1. `todo_write` 工具**整表替换**语义（"THE COMPLETE task list, replacing any previous list"）；
2. **工具返回值里回显完整清单** → 清单天然进历史、天然被模型看到、KV-cache 友好；
3. 发请求前，把历史里**过去的** `todo_write` 结果遮蔽成一行（"清单已更新，见最新一份"），只保留最新一份完整清单——防止清单快照在长历史里累积膨胀。

状态机：`pending / in_progress / completed`（与 Codex、Claude Code、OpenHands 一致）。**"至多一个 in_progress" 由框架校验并拒绝非法状态 + 给出错误回执**，不靠提示词——纯提示词约束会被模型绕过（Codex 把这条写进了工具描述，仍由框架兜底）。

### 7.4 唯一让 todo 参与循环的合法姿势：收工守卫

```text
step = Completed 且 inbox 空 且 projection.todos 仍有 pending / in_progress
   → 回注一条「清单尚有 N 项未完成」，继续一步（受 max_guard_steps 限制，默认 3）
   → 每次守卫在事件流里留痕，UI 可见
```

它只改变"输入数据与是否续步"，不改变循环形态。跨轮版本可借鉴 DSH 的 `goal-round-driver`（空闲时 `followup` 自动开新 turn）。守卫耗尽后由模型自己给出结论，并且**模型的自述不算完成证据**——这与主模块"执行完成不等于验收通过"的既有约定一致。

### 7.5 P1 唯一需要预留的东西

`todos` 是 projection。**只要 P1 的"事件 → projection 折叠"机制在，P3 加 todo 就是纯增量**（一个工具 + 一个投影 + 一个面板），循环不动。反过来，如果 P1 只做"一串消息 + 两个计数器"，P3 就要返工核心。

## 8. 与主模块的术语对齐

| 概念 | 主模块（Python） | harness | 处理 |
| --- | --- | --- | --- |
| turn | `agent_turns` 表：持久化 / `client_submit_id` 幂等 / 取消单位 | 同名同义 | **直接沿用**，不要第二套命名 |
| 一次模型调用 + 工具执行 | `tools/loop.py` 里的 `round`（`for round in range(max_rounds=4)`） | **step** | harness 统一叫 step；主模块改造时把 `round` 收敛掉，避免两套词长期互撞 |
| 多 agent 任务分工 | `workspace_tasks` / `task_execution`（每个 task 交给人设执行，带计划审核与验收） | 与 turn 内 todo **不是一回事** | 前者保留 `task`，后者叫 `todo` / `plan`，语义不混 |

主模块已有的、值得继承的既有约定：`checkpoint()` 在每步前与每个工具执行前消费用户插入的要求（工具循环的 `steer` 语义）；历史以 user 消息开头（`conversation.py:tail_history`）；工具结果必须能找到对应的调用（`has_pending_call`）。

## 9. 分期路线

| 阶段 | 内容 | 出口判据 |
| --- | --- | --- |
| **P1** | 数据契约（`harness-api::agent`）+ `harness-core::agent` 循环 + 事件日志与 projection（**P1 就上，含 fsync**）+ 单个 provider + 流式 + 工具执行 + 预算 + 全屏 TUI（含 6.3 的六个坑）<br>**已落地**：TUI 界面骨架（两栏布局、输入编辑、滚动、终端恢复、合帧），坑 1 / 2 / 4 / 6 已处理 | 能在 TUI 里完成一次带工具的 turn，事件日志可读，预算生效 |
| **P2** | 恢复与 fork：重放 JSONL 重建界面、崩溃补写 `Interrupted`、`--resume` / fork | 杀掉进程后恢复现场，界面与事实源一致 |
| **P3** | todo：工具 + projection + 面板 + 收工守卫，默认关闭 | 长任务开启后可见，日常对话不受影响 |
| **P4** | 压缩：阈值触发 + 换新窗口（不做逐轮滑窗）+ 防抖（防 "auto-compact thrashing"） | 长会话不撞上下文上限，压缩有事件可查 |
| **P5** | provider 插件化（模型层从 `harness-backup/` 以服务形式回归）+ 与主模块对接 | 主模块可选用 harness 执行对话 |

## 10. 调研依据

### 10.1 DeepSeek Harness（本地 checkout，commit 639ed01539，v0.2.0-rc.2）

| 结论 | 出处 |
| --- | --- |
| turn / step 两级实体 | `packages/core/agent-loop/src/agent.ts:296-396`（turn）、`:398-544`（step） |
| step 结束判据 = 无 tool call | `agent.ts:530-538` |
| turn 结束判据 = 数据 + 空队列 | `agent.ts:359-363` |
| 状态 = 事件日志 + projection | `agent-loop/src/index.ts:46-95`、`inbox.ts:18-24`、`todo/tool-todo/src/index.ts:123-134` |
| todo 不回流上下文 | `core/session/src/surface.ts:50-56`（`todo/write` 不在 surface 事件集合内）；全仓无 todo 的上下文消费者 |
| 无内置预算 | 全仓 `maxSteps` / `stepLimit` / `turnBudget` 零命中，README 自认 |
| 三条输入通道 | `followup` / `steer` / `inject`，`agent.ts:154-173` |
| 崩溃修复 | `core/session/src/repair.ts:209`、`agent-loop/src/index.ts:855-869` |

### 10.2 主流 harness（要点）

| 对象 | 关键事实 |
| --- | --- |
| [Codex CLI](https://github.com/openai/codex/blob/main/codex-rs/core/src/session/step_context.rs) | 唯一把 turn / step 建成一等对象的实现（`TurnContext` / `StepContext`）；`update_plan` 工具描述里写明 "At most one step can be in_progress at a time"；token 预算压缩换新窗口 |
| [Claude Code](https://code.claude.com/docs/en/how-claude-code-works.md) | `--max-turns` / `--max-budget-usd`；`Task*` 四件套（pending → in_progress → completed → deleted）；auto-compact 阈值触发；官方 troubleshooting 专列 "auto-compact thrashing" |
| [OpenHands](https://docs.openhands.dev/sdk/guides/context-condenser.md) | 事件流驱动，每步是 typed Event；`MAX_ITERATIONS=100`；`LLMSummarizingCondenser` 保留最近 + 摘要旧史 |
| [LangGraph](https://docs.langchain.com/oss/python/langgraph/graph-api.md) | super-step ≈ step；`recursion_limit` 默认 1000 并专设错误页 |
| [OpenAI Agents SDK](https://github.com/openai/openai-agents-python/blob/main/docs/running_agents.md) | `max_turns` 超限抛异常；`cancel(mode="after_turn")` + `RunState` 恢复（取消重规划派的代表） |
| [Aider](https://github.com/Aider-AI/aider/blob/main/aider/coders/base_coder.py) | 无 todo；反射循环 `max_reflections = 3` |
| [SWE-agent](https://arxiv.org/abs/2405.15793) | 无 todo；结论是接口设计直接影响 agent 行为与分数 |

### 10.3 三条铁律

1. 循环的边界判据是**数据**（有无 tool call、有无待办输入），不是信号或钩子顺序；
2. **todo 不产生 step**，它最多影响"输入数据"与"是否续步"；
3. **步数/预算必须有硬上限**，这是唯一一处不能照抄 DSH 的地方。

## 11. 已否决的方案

| 方案 | 否决理由 |
| --- | --- |
| 基于 todo 驱动 step | 因果颠倒；主流零先例；会让简单对话被迫规划（见 7.1） |
| 每步重新注入 todo 清单 | 无官方先例；烧 token 且破坏 KV-cache 复用（改用"工具结果回显 + 旧快照遮蔽"） |
| 把 `AgentHandle` 提到 `harness-api`、`Proxy::start` 接收它 | 会把最不稳定的接口面冻结成跨 dylib 承诺；P1 不需要（proxy 自己装配即可） |
| 删除整套 proxy 机制 | 要动 `HostApi` 字段 → `ABI_VERSION` +1、插件全重编；收益不抵成本（保留悬空即可） |
| 行式 REPL + 状态栏 | 已被否：选全屏 TUI，为 P3 的 todo 面板与将来的多会话布局留位 |
| 照抄 DSH 不做预算 | 它是库，本项目是产品级 harness（见 2.5） |

## 12. 未决问题

1. **事件日志格式**：JSONL 逐行 + fsync（DSH 路线）还是定长帧 + 校验和？fork / 回退的边界怎么定义（按 turn 切分？）。
2. **钩子清单**：`pre_step` 的否决语义（返回 reject 即 `Blocked`）、`turn_stopping` 能否 `steer`、`assistant_stream` 与持久化事件的先后——留待"钩子清单与扩展点"一轮定稿。
3. **`SessionStore` 的 trait 归属**：P1 只在 core 内部（与循环同 crate），还是直接定进 `harness-api` 让插件可替换存储？倾向后者留到 P2。
4. **多会话**：一个 proxy 里同时驱动多个 agent（多窗口/多会话）是否在计划内——影响 `Phase` 与事件通道的设计。
5. **工具并发**：是否允许并行执行工具（DSH 上限 10、结果按模型顺序提交），以及并发时"工具执行中插话"的排队点。

## 相关

- 模块总览与跨 dylib 契约：[harness](harness.md)
- 服务接口参考：[service-api](service-api.md)
- 上游生态调研：[harness-library-survey](harness-library-survey.md)
- 主模块任务体系：[agent-harness-architecture](agent-harness-architecture.md)、[task-execution](task-execution.md)
