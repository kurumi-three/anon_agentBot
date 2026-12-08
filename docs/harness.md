# harness 模块（Rust）

`anon_harness/` 是与主模块并列的独立模块，用 Rust 编写，按 cargo workspace 组织。
目标是一套自己的 agent harness（对标 DeepSeek Harness 的精简实现），它不导入 `personai/`
的源码，主模块也不导入它的源码；两个模块各自构建、各自发布产物。

当前形态是**原生动态库插件宿主**：宿主负责加载插件、维护服务注册表、转发查找请求，
并内置事件、模型目录、提供商、文件、执行、工具、启动代理、包目录、系统提示九个默认件；业务能力由插件（`.so` / `.dll`）
以服务形式提供，插件之间互相取用。插件注册同名身份即可接替默认件；
宿主自己要用这些服务，也一律经服务表取用，不直接依赖具体实现。

> **当前状态（2026-11-16）**：生成后端支持**流式补全**（SSE）与**工具调用**；TUI 已接线 ——
> Enter 把输入交给后台对话线程，助手正文按 Markdown 渲染，工具调用与结果各占一块。
> 工具经服务 `harness:tool` 登记，宿主内置 `read_file` / `write_file` / `use_pack` / `page_render` / `run_command`：
> 文件类工具一律走 `harness:fs`，`page_render` 与 `run_command` 经 `harness:exec`（前者起无头 chromium，后者执行一次程序）。
> 多模态：模型路线声明 `params.images` 后，工具结果里的图片以 `image_url` 内容进请求，模型能自己看图验证效果。
> 包目录 `harness:pack` 提供 character / skill：会话 system 带 catalog，
> 模型用 `use_pack` 按 `(kind, name)` 激活。跨 dylib 契约 `ABI_VERSION` **固定为 1**
> （2026-11-16 起：项目未发布版本，开发阶段不递增；破环变更改为宿主与全部插件**同批重建**，
> 历史递增沿革只留在 `lib.rs` 注释里作记录）。
> TUI 叠层已可用：`Ctrl+P` 命令面板、运行时切换生成后端、写工具执行前的授权确认。
> 三类能力都有真实后端：生成（预设 / llama / 本地 qwen3）、判别（本地 laya）、向量（本地 bge）。
> 本地后端在 `harness-local` 里进程内推理（candle），**不经 llama-server、不经 HTTP**，
> 见下文「本地进程内模型」。
>
> 本地决策模型（Laya）走 llama-server 的可行性验证记录见
> [本地决策模型（Laya）](/laya-decision-model)；本模块的 `laya` 提供商走进程内，用同一套权重。

## 目录结构

```text
anon_harness/
  Cargo.toml            workspace 虚拟清单（不产出根包；dev profile 只留行号、关闭增量）
  Cargo.lock            workspace 统一锁文件
  harness-api/          契约层 + 可复用基座（chat 模块依赖 serde / ureq）
    src/lib.rs            NamespacedKey（注册身份）+ ABI_VERSION + 公共导出 + export_plugin! 宏
    src/abi.rs            边界类型：RawStr / RawStrSlice / RawService
    src/plugin.rs         Plugin trait、PluginMeta、PluginInfo、PluginContext、PluginVTable
    src/priority.rs       Priority：Lowest..Highest
    src/config/           配置文件系统（复用基座）
      mod.rs               FileManager 门面 + 重导出
      spec.rs              文件声明：身份 / 相对路径 / 首次生成内容
      manager.rs           登记表 + 首次生成不覆盖 + 原子写 + 命名空间隔离
      error.rs             FileError：冲突 / 未登记 / 非法路径 / IO
    src/service/mod.rs    服务契约：ServiceInterface（const NAME）
    src/service/plugin.rs 服务插件侧入口：register / get
    src/proxy/mod.rs      启动代理契约：Proxy（能力）+ ProxyService（容器）
    src/tool/mod.rs       工具契约：Tool / ToolContext / ToolOutcome / ToolService（harness:tool）
    src/event/mod.rs      事件契约：EventId / Cancelled / EventListener / EventService / impl_event!
    src/event/agent/      agent 对话事件：轮步边界（turn）、工具门禁（gate）、输入投递（inbox）
    src/context/mod.rs    上下文：消息模板 + 重导出
    src/context/message.rs  消息类型（harness 中立格式，与 OpenAI 兼容 chat 协议对齐）
    src/context/event.rs    消息进出上下文的事件（UserMessage / AssistantMessage / ToolResult）
    src/context/history.rs  上下文管理 History（多轮成立的关键）
    src/context/session.rs  会话容器：身份 SessionId + 消息序列（暂只当容器用）
    src/model/mod.rs      能力契约：Model（公共身份）+ DecisionModel / Embedding + ModelRef + ModelService
    src/model/llm.rs      生成能力契约：LlmModel + Reply + Delta（流式增量）+ Fatal
    src/model/protocol.rs 判别协议：Question / Answer / Response / Answers
    src/provider/mod.rs   提供商契约：Provider（kind + load）+ LoadSpec + LoadError
                          + ProviderService（服务身份 harness:provider，统一 load；插件可注册自己的后端）
    src/pack/mod.rs       包契约：PackKind（agent / character / skill）+ Pack + PackService（harness:pack）
                          身份是 (kind, name)；包是数据，没有执行方法
    src/prompt/mod.rs     提示契约：PromptSlot（agent / rules / catalog / extra）+ PromptSection
                          + PromptService（harness:prompt）；保留名 RESERVED = agent / catalog（宿主渲染的块）
    src/chat/mod.rs       可复用基座：Chat（encode → post → decode）+ ChatSpec / ChatOptions / ChatParams
    src/chat/stream.rs    SSE 流式解析：增量回调 + 工具调用分片归并 + 结束原因/用量的收尾
    src/chat/transport.rs HTTP 传输：请求 / 探活双超时、流式读取、错误正文截断
    src/chat/wire.rs      OpenAI 兼容 wire 形状（工具定义 / 工具调用 / 流式块）
    src/chat/dialect.rs   方言钩子：路径 / 鉴权 / 附加字段 / 解码 / 探活（标准 OpenAI 实现）
    src/chat/deepseek.rs  DeepSeek 方言（thinking + reasoning_effort）+ 预设常量
    src/chat/presets.rs   服务商预设：一行一个 kind（插件也能复用）
    src/agent/mod.rs      对话数据契约：TurnId / StepId / Usage / StepOutcome / TurnEndReason 等
    src/sandbox/mod.rs    沙箱策略：SandboxMode / SandboxPolicy / Enforcement / writable_roots
    src/sandbox/fs.rs     文件契约：FileSystem / FsError / FsEntry / FsMetadata
    src/sandbox/exec.rs   执行契约：ExecRequest / ExecOutcome / SandboxRunner
    src/memory/mod.rs     占位：待后继功能实现
  harness-core/         宿主：数据目录 + 服务注册表 + 插件加载器 + 内置件 + TUI
    resources/            随二进制发布的文本资源（`include_str!` 编进产物，与 `src/` 同级）
      prompts/            默认提示词种子：agents / characters / skills 各一份 default.md
    src/main.rs           入口：配置 → 沙箱 → 内置件注册 → 插件加载 → 模型装配 → 启动代理
    src/config/           数据目录与系统配置：全局文件系统 + Config（强类型配置）+ 默认提示词种子
      prompt.rs           prompt 段：agent 选择（配置优先，ENV 兜底）
      mod.rs                AppConfig（version + 各段）+ Config::open（一次加载）
      files.rs              根路径解析 + 全局 FileManager + 宿主条目声明（唯一布局处；
                            含 agents / characters / skills 三个包目录）
      template.rs           模板生成（形状来自 Default，说明来自注释）
      models.rs             models 段（能力槽位 → 后端配置）
      sandbox.rs            sandbox 段（mode / workspace / 可写根 / readDeny / audit）
      exec.rs               sandbox.exec 段（后端选择与限额）
      error.rs              ConfigError（NoHome / Create / Files / Parse / Unsupported / Invalid）+ Problem
    src/logging/mod.rs      日志门面：控制台 + 文件双去处、HARNESS_LOG / HARNESS_TUI_DEBUG
    src/plugin.rs           加载器（dlopen、版本校验、元数据读取）
    src/service/mod.rs      服务门面（register / get）+ 宿主侧 ServiceManager
    src/service/registry.rs SERVICE_REGISTRY：服务自己的表
    src/proxy/              启动代理容器
      mod.rs                DefaultProxyService：名字归一化 + 同名覆盖 + 来源标注
      tui/                  内置 TUI 代理（全屏两栏界面；由 main.rs 登记）
        mod.rs              代理入口：名字 / 启动 / 环境提示
        session.rs          界面会话：装配依赖、终端事件循环、后台对话线程
        app.rs              AppState 与 reducer（流式块、工具块、Action → 状态迁移）
        editor.rs           多行输入编辑器（文本、光标、视觉行）
        input.rs            按键 → Action 映射
        overlay.rs          叠层：命令面板 / 后端选择 / 工具授权（状态与按键）
        view.rs             两栏布局渲染（左：对话 + 输入，右：信息；叠层最后画）
        terminal.rs         终端生命周期：备用屏 + raw mode + Drop / panic 双兜底
        markdown/           助手正文排版
          mod.rs             pulldown-cmark 事件 → 带样式的 Span（含缓存）
          wrap.rs            按显示宽度折行（CJK 两列）
          table.rs           表格列宽 / 对齐 / 截断
    src/tool/               工具容器与内置工具
      mod.rs                DefaultToolService：名字校验 + 登记 + 排序清单
      builtin/mod.rs        内置工具登记：read_file / write_file / edit_file / use_pack / page_render / run_command / read_image
      builtin/read_file.rs  读 UTF-8 文本（行号窗口，默认 2000 行 / 50 KiB）
      builtin/write_file.rs 整体覆盖写（父目录按需创建，回确认信封）
      builtin/edit_file.rs  局部替换（命中必须唯一，或显式 replace_all）
      builtin/use_pack.rs   按 (kind, name) 激活 character / skill，正文 + 包目录进上下文（agent kind 被拒）
      builtin/page_render.rs 离屏渲染本地 HTML / SVG 成 PNG（exec 起 chromium，产物落 renders/）
      builtin/run_command.rs 在沙箱里执行一次程序（exec 直通，输出 / 退出状态回给模型）
      builtin/read_image.rs  读本地图片交给模型看（扩展名 + 文件头校验，上限 8 MiB）
      builtin/support.rs    共用件：fs / exec 取用、路径解析、参数解析、模型可见信封
    src/pack/              包目录（harness:pack）：容器 + 文件加载
      mod.rs                service() 门面 + 启动日志摘要
      container.rs          DefaultPackService：key 是 (kind, name)，同名覆盖打来源
      loader.rs             ~/.harness/{agents,characters,skills}/*.md 解析（front matter 可选）
    src/prompt/            系统提示（harness:prompt）：按槽位拼段，**不含任何提示词文本**
      mod.rs               render：槽位顺序 + 块分隔 + 汇总日志（debug 落全文）
      container.rs         DefaultPromptService：段表（保留名拒收、同名替换打来源）+ agent 选择
      builtin.rs           agent 包取用（缺省 default）+ 包 catalog 渲染（只列 character / skill）
    src/agent/mod.rs         对话执行：上下文 → 流式调模型 → 工具步进（门禁 / panic 兜底 / 取消 / 重复止损）→ 回写
    src/event/mod.rs         事件服务默认实现（harness:event）
    src/model/mod.rs         模型目录默认实现（harness:model）：三个 canonical key 的默认件
    src/model/offline.rs     生成 / 判别 / 向量的降级默认件
    src/provider/mod.rs      实现侧：parse_params 辅助 + 环境变量回退（契约在 harness-api）
    src/provider/container.rs 提供商容器默认实现（harness:provider）：kind 表 + 来源标注；内置件由 main 登记
    src/provider/assemble.rs 装配器：models 段 → 提供商 → 目录（逐条容错 + 能力校验）
    src/provider/llama/      本地 llama.cpp 后端：托管 / 外部两种形态
      server.rs              llama-server 生命周期：挑端口 → spawn → 等就绪 → shutdown
      dialect.rs             /v1 路径、无鉴权、chat_template_kwargs、/health 探活
    src/sandbox/            沙箱：策略 + 包含判定 + 审计 + 文件 / 执行两个能力
      mod.rs                子系统入口：策略解析（PolicyResolver）+ fs + exec
      policy.rs             策略解析与可写根
      containment.rs        路径解析 + 包含判定（只给 fs 用）
      audit.rs              变更审计
      fs/                   文件中间层（harness:fs）：围栏 + 原子写 + 审计
        mod.rs              FsHub
        local.rs            本地原子写（同目录临时文件 + 改名）
      exec/                 程序执行（harness:exec）：探测 → 包装 → 执行 → 回收
        mod.rs              初始化 / 服务注册 / 退出回收
        runner.rs           SandboxRunner 实现（danger 模式直通）
        bwrap.rs            bwrap argv profile（Linux 首选）
        landlock.rs         Landlock ruleset + pre_exec（Linux 兜底）
        windows.rs          Windows fail-closed 骨架
        process.rs          spawn / stdin / 输出截断 / 超时杀进程组 / 回收
        probe.rs            后端探测（一次，缓存）
        settings.rs         从 sandbox.exec 派生的执行限额
  harness-local/        本地进程内模型（candle 推理；三类能力各一个提供商，插件也能依赖它）
    src/lib.rs            三个 Provider 常量（BGE / LAYA / QWEN3）+ 模块说明
    src/state.rs          异步加载槽位：Pending → Loading → Ready / Failed
    src/weights.rs        模型目录文件校验（缺文件在装配期就报）
    src/bge.rs            BGE 句向量（Embedding）：BERT + [CLS] 池化 + L2 归一化
    src/laya/             Laya 决策模型（Decision）：ModernBERT + 决策头
      bundle.rs           bundle 配置解析（encoder_config / rl_agent_config / 特殊 token）
      encode.rs           序列拼装：[CLS] 题型 题面 [SEP] [MASK] 选项… [SEP] state [SEP]
      head.rs             决策头：type_emb + 2 层 encoder + scorer
    src/qwen3/            Qwen3-0.6B（Llm）：GGUF 量化 + 本地采样
      template.rs         ChatML 渲染与思考段拆分
      sampler.rs          重复惩罚 → 温度 → top-k → top-p → 多项式采样
  harness-example-plugin/  示例插件（cdylib，测试用；也可接替宿主服务）
  target/               统一构建产物（已忽略，不提交）
```

依赖表：

| crate | 依赖 | 说明 |
| --- | --- | --- |
| `harness-api` | `serde` 1（derive）、`serde_json` 1、`ureq` 3 | 契约层 + 可复用基座。契约模块（`abi` / `plugin` / `service` / `proxy` / `tool` / `event` / `context` / `agent` / `model` / `provider` / `sandbox`）零第三方依赖；`config` 只用标准库；`chat` 基座用 serde（wire / 参数解析）与 ureq（阻塞 HTTP，含 SSE 读取） |
| `harness-core` | `harness-api`、`libloading` 0.9.0、`serde` 1（derive）、`serde_json` 1、`log` 0.4、`crossterm` 0.28、`ratatui` 0.29、`unicode-width` 0.2、`pulldown-cmark` 0.13（`default-features = false`）；Linux 另加 `libc` 0.2（Landlock / 信号） | 宿主。`dlopen` 与 C ABI 交互、数据目录与 JSON 落盘、模型装配与调用、内置 TUI 与 Markdown 排版都在这一侧。crossterm 0.28 与 ratatui 0.29 是配套版本，不要单独升；Markdown 只取解析器（关掉 html 导出与 getopts）。HTTP 走 `harness-api` 的 `chat` 基座，宿主不直接依赖 HTTP 客户端 |
| `harness-local` | `harness-api`、`candle-core` / `candle-nn` / `candle-transformers` 0.11、`tokenizers` 0.23（`onig`）、`serde` 1（derive）、`serde_json` 1、`log` 0.4 | 本地进程内推理（BERT / ModernBERT 决策头 / Qwen3 GGUF + 采样）。只依赖契约层；宿主按 `kind` 调用它的三个 Provider。 |
| `harness-example-plugin` | `harness-api`、`serde` 1（derive）、`serde_json` 1（`crate-type = ["cdylib"]`） | 示例插件。插件自带提供商时自己解析 `LoadSpec::params`，宿主不为它背依赖 |

约定：**子目录名与包名保持一致**（`harness-api/` ↔ `harness-api`），包名用小写 kebab-case。
新增 crate 时在根 `Cargo.toml` 的 `members` 中登记**目录名**，引用它的依赖写成
`包名 = { path = "../目录名" }`。子 crate 不单独声明 `Cargo.lock` 与 `target/`。

## 为什么必须走 C ABI（实测硬约束）

宿主与插件各静态链接一份 `harness-api`（rlib 被链了两次），因此**同一个类型在两侧是两个类型**。
下面的清单来自独立 PoC `dylib-plugin-demo/`（未纳入版本库）的实跑结论：

| 事项 | 结论 |
| --- | --- |
| `String` / `Vec<T>` / `Arc<dyn T>` / `Option<Vec<T>>` | **可按值跨，但它不是"纯数据"**：布局与 drop glue 没有稳定保证，能成立靠的是**同一工具链 + 同一分配器** —— 两侧的 `System` 分配器都落到**进程级堆**（Windows `GetProcessHeap` / Linux libc），所以一侧分配、另一侧释放仍落在同一个堆上。仓库里早就是此形态：`Cancelled::cancel(impl Into<String>)` 由插件分配、由宿主释放，`GreeterService::greet(..) -> String` 同形，`harness:model` 的 `Answers` 同理。（2026-10-14 本仓库实跑复核：示例插件注册 `DecisionModel`、宿主跨 dylib 调用并释放其返回的 `Answers`，进程正常结束。此条与下方"为什么必须走 C ABI"的早期 PoC 结论不同 —— 以本仓库实跑为准） |
| 自定义 `#[global_allocator]` / 单侧 `crt-static` / 两侧 rustc 版本不一致 | **会打破上一条**：前两者造成两个独立堆（跨侧释放 = 堆损坏），后者造成 vtable 布局不一致（含 trait upcasting）。这三条属于**插件契约**，宿主与插件都必须遵守 |
| `&str` / `&[&str]` | 不能跨边界（胖指针，甚至两层胖指针）。改用 `RawStr`（指针 + 长度）与 `RawStrSlice` |
| `&str` 与 `RawStr` 的布局 | 二者都是 `(ptr, len)`，可把 `&'static [&'static str]` 直接重解释成 `RawStrSlice`：**零分配、零泄漏**。前提用编译期断言（大小 / 对齐）+ 契约测试兜住 |
| 泛型方法 | 不能跨边界。调用方必须能命名具体类型，而类型定义在插件里 |
| trait object | **指针可以传**（vtable 随胖指针一起走，`&mut dyn Event` 与 `&dyn EventListener` 就是这么用的）。**但不能靠 `TypeId` / `downcast` 还原具体类型**：同一 crate 编两份，`-C metadata` 不同，类型永远认不出 |
| 字符串 | 不保证 NUL 结尾，必须按长度截取 |
| 内存所有权 | 优先"谁分配谁释放"；**跨侧释放只在上面"同一分配器"的前提下成立**。传裸缓冲时用 `Box<[u8]>` 而不是 `Vec::with_capacity`（后者实际容量可能大于请求值） |
| panic | 穿透 `extern "C"` 边界会 abort 整个进程（退出码 134）。**宿主的 `catch_unwind` 救不住**，必须由插件侧兜住 |
| `Library` 生命周期 | 必须比函数表指针活得久，否则调用已卸载的代码 |
| `static` | 宿主与插件各有一份。插件不能直接访问宿主的注册表或日志系统，必须用宿主传进来的对象（`PluginContext`） |
| 契约版本 | 第一个查、且必须早于其他任何符号调用；破坏兼容的改动 +1 |
| **枚举判别式** | **也是 ABI 的一部分**：跨边界的枚举（如 `ModelRef`）加 / 删 / 重排变体，会让旧插件写入的判别值被新宿主读成**另一个变体** —— 不报错、只静默错位，最终走到错误的 vtable。变体只追加在末尾，且**追加同样必须 +1** |

## 跨边界契约

两个导出符号（由 `export_plugin!` 生成，签名固定）：

```text
plugin_abi_version() -> u32            契约版本，宿主第一个查它
plugin_entry() -> *const PluginVTable  只返回函数表；上下文只在 on_load 传入
```

宿主在 `on_load` 时交出三个**对象**（`PluginContext`），没有中间的能力表：

```rust
pub struct PluginContext {
    // 两个都是方法，字段私有：上下文只由宿主构造
    pub fn logger(&self) -> &dyn Logger,           // context.log(level, msg)
    pub fn services(&self) -> &dyn ServiceManager, // 注册 / 查找服务
}
```

服务管理器的方法刻意**非泛型**（trait object 不能带泛型方法）：按接口类型的入口留在
`service::register::<dyn I>` / `service::get::<dyn I>`，它们先算 `I::NAME`、把实现擦成
`RawService`，再交给管理器。`key` 仍是 `NamespacedKey`：完整 key 就是表 key，命名空间参与
隔离（同名可并存）；`priority` 目前固定传 `Priority::Normal`，接替靠"后注册者覆盖"。

启动代理**不经过上下文**：容器本身就是服务 `harness:proxy`，插件用
`service::get::<dyn ProxyService>` 取到后按名字 `register`（见「启动代理」一节）。

插件交回的函数表 `PluginVTable`：

```rust
pub struct PluginVTable {
    // 元数据：投影在插件侧完成，宿主只拿纯数据（借用语义）
    pub meta_name: unsafe extern "C" fn() -> RawStr,
    pub meta_depends: unsafe extern "C" fn() -> RawStrSlice,
    pub meta_soft_depends: unsafe extern "C" fn() -> RawStrSlice,
    // 生命周期：入参是 `*const PluginContext`，返回 LIFECYCLE_OK(0) 或 LIFECYCLE_PANICKED(1)
    pub load: unsafe extern "C" fn(*const PluginContext) -> i32,
    pub enable: unsafe extern "C" fn() -> i32,
    pub disable: unsafe extern "C" fn() -> i32,
}
```

元数据走**三个 getter**，而不是「返回结构指针」：投影代码留在插件侧，宿主只收 `RawStr` /
`RawStrSlice` 这类纯数据。好处是跨边界没有一个元数据结构需要维护 —— 加一个元数据字段是
在函数表尾部加一个 getter（插件重新编译即可），而不是改一个所有插件共用的 `#[repr(C)]` 布局。

生命周期返回**结果码**（`LIFECYCLE_OK` = 0 / `LIFECYCLE_PANICKED` = 1），宿主据此把某个插件
标记为失败，而不是让整个进程倒下。

### `ABI_VERSION`：开发阶段固定 1（2026-11-16 更新）

`ABI_VERSION` **固定为 `1`**，不随契约变化递增。

理由：项目尚未发布任何版本，仍处于第一个开发阶段，不存在"旧插件配新宿主"的兼容义务。
早期曾按"每次破环变更 +1"执行（版本累积到 9，沿革见 `lib.rs` 注释），但这只会制造
**假兼容负担** —— 每次改契约都要维护版本历史、文档与判据，而实际并不存在需要保护的旧插件。

现在的操作方式：跨边界布局 / 枚举变体 / 能力 trait 方法变化时，**同批重建宿主与全部插件**
（同一工具链 + 同一分配器，插件产物不跨构建复用）。版本闸门仍然保留 ——
加载时仍校验 `plugin_abi_version` 相等（`LoadError::VersionMismatch` 不变），
此时它只用于粗筛"不是本构建产出的野插件"，不再是破环变更的计数器。

首次对外发布（v1）之后再恢复递增判据；发布前，下面这张表描述的就是**恢复后**的判据：

| 变更 | 发布后要 +1 吗 | 为什么 |
| --- | --- | --- |
| 函数表 / `PluginContext` 增删字段 | 要 | 布局变化，旧插件按旧偏移读字段 |
| 新增一个导出符号 | 不要 | 旧插件不提供它，宿主按 `MissingEntry` 处理（可选符号） |
| **跨边界枚举增删变体** | **要** | 判别式移位 → 静默错位（见下） |
| 纯新增不跨边界的类型 / 仅 `harness-core` 内部重构 | 不要 | 不进 dylib |

**为什么枚举变体最危险**：`ModelRef` 从 `{Decision, Embedding}` 变成 `{Llm, Decision, Embedding}` 时，
旧插件写入的判别值 `0`（旧的 `Decision`）在新宿主里被读成 `0`（新的 `Llm`）——
于是宿主拿着一个判别模型去调 `complete()`。**这一步不报任何错**，实测现场只表现为宿主打印
"harness:decision 不是判别模型"（匹配失败），重建插件后立刻恢复正常。

所以开发阶段的纪律是：**任何跨边界类型变动都要同批重建插件**，不要指望版本闸门替你拦住
不匹配的旧产物（它现在只校验 1 == 1）。

> 顺带记住构建顺序：`cargo run -p harness-core` **不会重建示例插件**（它不是 `harness-core` 的依赖）。
> 契约变了之后要先 `cargo build`（构建整个 workspace），否则你跑的是上次的插件产物。

## 插件元数据：PluginMeta

插件身份**只有一个来源** `PluginMeta`（对应 Bukkit `plugin.yml` 的 name / depend / softdepend），
不再单独定义 `ID` 常量 —— 否则同一个名字要在两处维护。
它由插件作者**写在 `impl Plugin` 的关联常量里**，用 Rust 原生类型，不需要手工包装：

```rust
pub struct PluginMeta {
    pub name: &'static str,
    pub depends: &'static [&'static str],
    pub soft_depends: &'static [&'static str],
}
```

这些字段是胖指针，不能直接过边界，所以跨 dylib 由 `export_plugin!` 生成的三个 getter
逐个投影（见上一节）。投影**零分配**：`&str` 与 `RawStr` 布局一致，只借指针。

宿主侧读成自己的 `PluginInfo { name, depends, soft_depends }` —— 与 `PluginMeta` 的区别只在
所有权：元数据是插件里的静态借用（插件卸载即失效），`PluginInfo` 把字段拷成 `String` /
`Vec<String>`，插件停用之后照样能拿来做诊断。`name` 为空视为非法插件，拒绝加载。

`depends` / `soft_depends` 目前只是**被宿主读到并打印**，依赖拓扑排序尚未实现。

## 插件运行时上下文：PluginContext

`PluginContext` 由宿主在 `on_load` 时传给插件**一次**，**由 `export_plugin!` 自动保存**：
宏在插件 crate 里生成槽位与 `self.context()` 访问器，插件不用声明字段、不用写 `store`。
`on_load` 本身**有默认空实现**（对应 Bukkit 的 `onLoad`），只在需要加载期准备时才实现。
`on_enable` / `on_disable` 都不接收参数，用 `self.context()` 取。它携带两样东西：

| 成员 | 用途 |
| --- | --- |
| `logger: Arc<dyn Logger>` | `context.log(LogLevel::Info, "…")`；宿主实现，插件只看到"写一条日志" |
| `services: Arc<dyn ServiceManager>` | 服务注册 / 查找 —— `service::register(context, …)` / `service::get(context)` 从它取；启动代理容器（`harness:proxy`）也在这里 |

上下文**不放在任何全局位置**：它由宿主入口（`main.rs`）构造，只在 `on_load` 时交给插件一次，
由宏生成槽位保存。内部是 `Arc`，插件要留到生命周期之后用（事件监听器、后台线程），
`self.context().clone()` 一份即可。示例插件的事件监听器就是这样做的。

> **为什么不给一个全局上下文/能力表**：插件是 cdylib，静态量在宿主与插件里各有一份副本，
> 全局变量本来就不可能共享。服务由入口持有、按需传递，既可靠又不会被全局状态绑死
> （参考 LiveGet 主类的做法：管理器在 `initialize()` 里建好，显式传给需要它的对象）。

> 别与 `harness-api/src/context/` 混淆：那是 **LLM agent 的上下文**（消息类型、`History`、
> 会话容器 `Session`），与插件运行时上下文无关。

## 服务注册表

`harness-core/src/service/registry.rs`，对应 Bukkit 的 `ServicesManager`：

- 句柄是**类型擦除**的 `RawService`（等价于 Java 的 `Object` 引用），取出时由调用方按接口还原；
- 同名接口按 **优先级** 接替：`priority >= 现有优先级` 才被接受，返回 `false` 表示被拒；
- `Priority` 档位：`Lowest` 0 / `Low` 1 / `Normal` 2（默认）/ `High` 3 / `Highest` 4。

插件侧 API（`harness-api/src/service/`）：

| API | 用途 |
| --- | --- |
| `register::<dyn I>(context, &IMPL)` | 注册服务实现 |
| `unsafe get::<dyn I>(context)` | 按**接口**取服务，接口类型就是 key |
| `context.log(level, message)` | 写一条插件日志（日志器由上下文携带） |

`ServiceInterface::NAME` 是服务身份（[`NamespacedKey`]：命名空间 + 接口名），
**挂在接口类型上**（`impl ServiceInterface for dyn GreeterService + 'static`）：
注册的是实现、查找的是接口，换实现时使用方代码不用改。
命名空间通常是插件名 —— 两个插件都叫 `greeter` 也不会互相顶替。

**当前没有服务版本 / 没有优先级**：同名身份重复注册时后注册者覆盖，宿主察觉不到冲突。
`register_with` 这种指定优先级的方法已删除（用不到）。

## 启动代理：宿主内置基础启动方式，插件可接替

启动代理是**服务**（`harness:proxy`）：容器 `DefaultProxyService` 在启动时登记进服务表，
之后宿主与插件都经 `service::get::<dyn ProxyService>` 取到**同一个实例**。

```text
宿主编排：登记容器（main.rs）
          → 登记内置代理（proxy::service()?.register(&TUI, "harness")）
          → 加载插件（dlopen → 读元数据 → load → enable）
              └─ 插件可选：注册自己的代理（同名即接替内置 tui）
          → 按名字取回并启动（proxy::service()?.get(kind)?.start()）
          → 代理结束后再停用插件
```

| trait | 角色 | 内容 |
| --- | --- | --- |
| `Proxy` | 一个启动方式 | `name()` + `start()` |
| `ProxyService` | 容器 | `register(&dyn Proxy, plugin)` + `get(name)` |

```rust
use harness_api::proxy::{Proxy, ProxyService};
use harness_api::service;

struct Web;

impl Proxy for Web {
    fn name(&self) -> &'static str { "web" }
    fn start(&self) { /* 起 HTTP 服务… */ }
}

static WEB: Web = Web;

impl Plugin for MyPlugin {
    fn on_enable(&self) {
        let context = self.context();
        // 容器本身就是服务，不需要额外的上下文通道
        if let Some(proxies) = unsafe { service::get::<dyn ProxyService>(context) } {
            proxies.register(&WEB, <MyPlugin as Plugin>::PLUGIN_META.name);
        }
    }
}
```

### 名字是唯一的，命名空间只作来源标注

启动方式是**全局唯一**的（一个宿主同一时刻只有一种），所以：

- 表的 key 就是 `Proxy::name()`，**不做归一化** —— `tui` 与 `hello:ui` 是两个名字；
- 注册与查找都按名字精确匹配，`register` 同时记下来源（插件名或宿主的 `harness`）；
- 同名一律**后注册者覆盖**，宿主记一条信息：
  `覆盖注册：tui（hello:tui 覆盖了 harness:tui）`；
- 因此没有优先级，`register` 也没有 priority 参数 —— 启动方式本来就只有一个。

这与 service **刻意相反**：服务同名可以并存（两个插件都叫 `greeter` 也不互相顶替），
因为服务是多实例、启动代理是单实例。

### 文件分工

```text
harness-api/src/proxy/mod.rs   Proxy + ProxyService（纯契约，零第三方依赖）
harness-core/src/proxy/mod.rs  容器 DefaultProxyService + 静态 SERVICE + service()
harness-core/src/proxy/tui/    内置实现（界面见「内置 TUI 代理」一节）
```

**加一种内置方式 = 加一个实现文件 + 在 `main.rs` 里登记一行。**

宿主侧：`proxy::service()?.register(&IMPL, "harness")` / `proxy::service()?.get(kind)`；
命令行第一个参数选启动方式，缺省 `tui`，未注册时报错退出。
插件侧：先 `service::get::<dyn ProxyService>(context)` 取容器，再 `register` —— 没有单独的
`get_proxy`，挑哪种启动是宿主的事。

> **为什么代理不挂在 `ServiceInterface` 上**：`ServiceInterface` 要求实现方提供 `const NAME`，
> 而代理的身份是**运行时名字**（`Proxy::name()`，`&'static str`），且要能被 `dyn` 擦除存储 ——
> 关联常量与 `dyn` 兼容不可兼得（E0038），所以容器单独用 `ProxyService` 这个服务身份。

## 内置 TUI 代理

`tui` 是宿主**唯一的内置启动方式**（身份 `harness:tui`），由 `main.rs` 在加载插件**之前**
注册、在插件就绪**之后**启动 —— 插件生命周期日志打在切屏之前，用户看得见（顺序见
[对话循环与 TUI 代理](harness-agent-loop.md) 5.3）。

### 当前形态：全屏两栏对话界面

```text
 提示  空闲（上一轮：完成）                                  ╭ 信息 ────────────────╮
 你    帮我看看 workspace 里的笔记〔整行铺底色〕             │ 信息栏               │
 助手  好的，我先读一下。                                     │                      │
 思考  （思考模式的推理内容，灰色斜体，按 Markdown 排版）      │ 第 1 轮：执行工具     │
 工具  调用 read_file {"path":"notes.md"}                     │ read_file…           │
 工具  read_file 结果：1  # 笔记…（超 600 字符截断预览）       │                      │
                                                             │                      │
╭ 输入 ──────────────────────────────────────────────────╮ │                      │
│ 再把结论整理成三条                                       │ │                      │
│                                                        │ │                      │
╰── Enter 发送 · Alt+Enter 换行 · Esc 清空 · Ctrl+C 退出 ╯ ╰──────────────────────╯
```

- **左栏**：上为**内容区**（对话记录，无边框、可滚动），下为输入框（有边框、**默认 3 行内容**，随内容长高，上限 8 行）；
  两者内容**左对齐**（无框面板补一格顶替边框）；
- **右栏**：信息栏（有边框），当前只有一行状态（等待模型 / 执行工具 / 空闲并带上一轮结束原因），
  布局骨架不动，后续换内容；
- 面板之间留 1 列 / 1 行间隙；内容与面板边缘之间留 1 格左右边距（不贴边）。

### 观感调节点（都在 `view.rs` 顶部常量）

| 常量 | 作用 |
| --- | --- |
| `CHAT_BORDERS` | **内容区边框：当前为 `Borders::NONE`**（无框，靠底色与留白分区） |
| `INPUT_BORDERS` / `INFO_BORDERS` | 输入框与信息栏边框：当前 `Borders::ALL`。想要单边线就写 `Borders::TOP` 等 |
| `PANEL_PADDING_X` | 内容与面板边缘的左右边距（交给 `Block::padding`，`block.inner()` 会算进去） |
| `BACKGROUND_INSET_X` | 色块左右各内缩的列数：让它对齐"输入框边框以内"的区域，而不是贴面板边缘 |
| `USER_BLOCK_BG` | 用户消息块的底色：整行铺满，把"我说的话"与助手正文分开 |
| `INPUT_BG` | 输入框底色：**当前为 `None`**（跟随终端背景，光靠边框已足够区分输入区） |
| `INPUT_MIN_ROWS` / `INPUT_MAX_ROWS` | 输入框默认内容行数（3）与其上限（8） |
| `PANEL_GAP` / `LEFT_COLUMN_PERCENT` | 面板间隙、左右栏宽度比例 |

五条实现约定（每条都对应一次实测踩坑）：

1. **边距用 `Padding::horizontal`，别手写 `Padding::new`**：后者的参数顺序是
   `(left, right, top, bottom)`。曾经把 `right` 当成 `top` 传，多出的 1 行顶部边距
   **把输入框内容区压成 0 高** —— 表现是"输入完全正常，但一个字都看不见"。
2. **无边框面板要连标题一起省掉**：ratatui 即便没有边框也会把标题渲染在内容区第一行，
   白占一行；`panel()` 里对 `Borders::NONE` 直接不设标题。
   **同时多补一格边距**（`BORDERLESS_PADDING_X = PANEL_PADDING_X + 1`），顶替边框让出的那一列 ——
   这样"无框的内容区"与"有框的输入框"里的文字仍然左右对齐（`panel()` 内聚这条规则，
   任何面板去框后都会自动对齐）。
   **对齐分两级**：① **色块**左右各内缩 [`BACKGROUND_INSET_X`] 列（`background_band`），
   正好落在"输入框边框以内"那块区域上 —— 有色块时视觉对齐的参照是色块，不是文字；
   ② **文字**再由 padding 缩进对齐。只对齐文字会让色块边缘悬在中间，看起来是错位的；
   色块贴到面板最边缘同样不好看。
3. **底色由 `Option<Color>` 控制**，改 `None` 即跟随终端背景（旧终端对真彩支持有限时的降级路径）。
4. **底色在文本写完后再整行刷**（`buf.set_style`）：ratatui 写宽字符时会 `reset()` 后一格，
   先铺的底色会被中文一个个打断 —— 这是实测踩出来的，不是风格问题。
5. **颜色受 `NO_COLOR` 影响**：crossterm 见到 `NO_COLOR` 环境变量会丢弃全部颜色序列
   （只剩加粗 / 斜体），此时界面退化为无色，属预期行为。

### 键鼠与粘贴

| 输入 | 行为 |
| --- | --- |
| `Enter` | 提交：把输入交给后台对话线程（一轮进行中不可重复提交） |
| `Alt+Enter` / `Shift+Enter` | 输入区换行 |
| `Ctrl+P` | 打开 / 关闭命令面板 |
| `Esc` | 有叠层时关闭它（授权弹窗按拒绝）；对话线程在跑时取消本轮；否则清空输入 |
| `Ctrl+C` | 退出（raw mode 下它不是 SIGINT，必须自己映射；挂起的授权会回成拒绝） |
| `↑` `↓` / `Tab` / `Shift+Tab` | 叠层里逐项选择（命令面板与后端选择支持过滤） |
| `←` `→` `↑` `↓` / `Home` / `End` | 输入框内移动光标（行首 / 行尾） |
| `Ctrl+↑` `Ctrl+↓` / `PgUp` `PgDn` | 对话区逐行 / 逐页回看，回到底部自动恢复跟随 |
| `Ctrl+End` | 回到对话底部并恢复跟随 |
| **鼠标左键** | 点击输入框 → 光标移到点击处（点击别处不动） |
| **滚轮** | 滚动对话区（自动解除跟随），一次刻度固定 3 行 |
| **粘贴** | `Ctrl+Shift+V` 粘贴整段文本（含中文、多行） |

与 [对话循环与 TUI 代理](harness-agent-loop.md) 6.4 的原始键位表有两点差异，都是为了编辑手感：
`Home` / `End` 归输入框，滚动回底改用 `Ctrl+End`；逐行回看改用 `Ctrl+↑` / `Ctrl+↓`。

滚轮一次固定滚 3 行（`proxy/tui/app.rs` 的 `WHEEL_LINES`），各平台一致：只有 Windows 有「每次滚动的行数」
这个系统设置，Linux / macOS 没有等价项，跟着读会让同一份界面的手感分成两套。叠层里的滚轮仍是
逐项选择，不受这个步长影响。

> **为什么必须显式开 bracketed paste**：终端基本**不支持输入法直接往 TUI 送中文**
> （GNOME Terminal / Konsole 都是如此，kitty / WezTerm 才支持 IME）。粘贴因此是中文进 TUI 的
> 主要途径：开了之后粘贴内容作为**一个 `Event::Paste`** 到达，不开则退化成逐字符的按键流
> （原子性没了，长文本还可能被终端截断）。
>
> **开了 mouse capture 的代价**：终端原生拖拽选择失效，多数终端仍可用 `Shift` + 拖拽绕过。

### 按键没反应怎么排查

界面正常但打字没反应，几乎都是**环境**问题而不是程序问题。先按顺序排掉三种：

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 启动时打印 `TUI 退出：No such device or address (os error 6)` | 没有控制终端（重定向、CI、非终端环境） | 在真实终端里运行 |
| 启动时打印「标准输入不是终端」提示 | IDE 的 Run 窗口默认不是终端 | 换系统终端，或在 IDE 里开启 `Emulate terminal in output console` |
| 界面正常、按键无效、日志里**一条事件都没有** | 按键根本没到进程（终端/IDE 吞掉了） | 换终端；若用的是输入法打中文，改用**粘贴**（终端通常不支持 IME 直送中文）|
| 日志里有按键（需自行加日志）、状态也对，但**输入框里看不见文字** | 渲染问题：输入框内容区高度被压成 0（回归项：`Padding::new` 参数顺序 / 输入区高度计算） | 看 `view.rs` 的 `input_height` 与 `panel()` 的 padding |

**日志定位**：TUI 自身只在启动失败 / 退出错误时写日志（`target: tui`）；全屏期间日志只落
`~/.harness/logs/harness.log`，控制台去处已在进 TUI 前关掉。`HARNESS_TUI_DEBUG=1` 仍等价于
把全局级别提到 `debug`，但当前 TUI **不做逐按键诊断** —— 按键是否到达进程，只能靠环境项排查
（换终端 / 用粘贴 / 在真实 TTY 里跑）。日志里出现 `[tui] 退出：...` 说明 TUI 已异常退出，
原因在冒号后面。

### 对话接线（已实现）

`Enter` 提交把文本交给后台线程里的 `Agent::say`，界面线程继续响应；模型增量经 channel 回流，
界面按「先吃完一批事件再重绘」落地。一轮内：

- 助手正文按 Markdown 渲染（标题、列表、代码块、表格、引用、链接）；
- 思考模式的推理内容单独一块（`Role::Reasoning`，灰色斜体）；
- 每次工具调用先显示「调用 工具名 参数」，结果块带预览（超 600 字符截断并标注总量）；
- 结束原因决定旁注措辞：拦截 / 取消不再显示成「失败」。

工具清单每步从 `harness:tool` 取（按名字排序）；文件类工具受 `harness:fs` 围栏约束，
进程类工具（`page_render` / `run_command`）一律走 `harness:exec`，由执行后端按同一份策略隔离。

### 叠层（弹窗）

四个叠层共用一套栈：命令面板、模型 / 后端选择、模型参数、工具授权。实现是「底层照常画 → 叠层最后画」，
没有窗口系统 —— 每个叠层是一个居中矩形，`Clear` 清掉底层字符后再画面板（`overlay.rs` 管状态与
按键，`view.rs` 管绘制）。栈顶独占输入，底下的叠层只负责显示；`Esc` 关掉栈顶。

- **命令面板**（`Ctrl+P`）：输入过滤（不区分大小写，匹配标题与描述），`↑↓` 选择、`Enter` 执行。
  当前命令：切换模型 / 后端、模型参数、清空输入、回到底部、退出。
- **模型 / 后端选择**：列出 `ProviderService::kinds()`（已排序），`Enter` 用**空参数**装载选中的
  提供商（预设读环境变量与默认值，插件用自己参数的默认值），成功后 `Agent::set_model` 切到下一步
  生效，并把模型登记回 `harness:llm`。需要目录或密钥的后端会失败，原因写进对话记录，界面不崩。
- **模型参数**：列出当前生成后端可在运行时改的参数 —— 推理档位（`off` / `low` / `high` / `max`）与
  输出上限（服务端默认 / 2048 … 65536 token）。`↑↓` 选行、`←→`（或 `Tab` / `Shift+Tab`）循环改值，
  改一次就调一次 `LlmModel::configure`，下一次请求即按新参数走；后端拒绝时只提示、不改状态。
  入口只在模型自报 `options() -> Some(..)` 时出现（远端 `chat` 后端；本地权重与降级件没有）。
- **工具授权**：模型请求执行有副作用的工具（内置 `write_file` / `edit_file` / `run_command`）时，对话线程在
  `ToolCallRequested` 之后阻塞，等界面回决定；`允许一次` / `本次会话总是允许` / `拒绝`，
  `Esc` 等同拒绝，`y` / `a` / `n` 是快捷键。拒绝不终止轮，原因作为失败结果回到模型。

没有叠层、但有回合在跑时，`Esc` 是**取消本轮**：置取消标志，对话线程在下一个步边界收尾
（正在进行的模型 / 工具调用会跑完，避免上下文里留下没有结果的工具调用）。
  「总是允许」只对本次会话生效（进程退出即失效）。

叠层打开时，弹窗以外的区域会压一层**蒙版**：逐 cell 把前景色降到 55%、背景色降到 40%，
终端默认色统一换成深灰；弹窗矩形原样保留，所以弹窗与背景的对比被拉开，叠两层时下层也会被压暗。
终端没有 alpha 合成，`NO_COLOR` 下 crossterm 会丢弃颜色序列，此时退化为 `Modifier::DIM`。

叠层打开时鼠标点击与滚轮都不再落到输入框 / 对话区（点击忽略，滚轮改作列表选择）；
授权请求到达时即使命令面板开着，也会压在它上面。

### 三条兜底与三个终端能力（已实现）

`terminal.rs` 进入时显式打开三样东西，退出时全部还原（`Drop` + panic hook 双保险）：

1. **raw mode**：按键逐字节送达，不被行缓冲扣住；
2. **bracketed paste**：粘贴整段到达（中文进 TUI 的主要途径）；
3. **mouse capture**：点击定位光标、滚轮滚动（代价见上）。

**终端恢复**：`Terminal` 在 `Drop` 里退出备用屏、关鼠标与粘贴、关 raw mode、恢复光标；
panic hook 走同一条幂等 `restore_screen()`，因此正常退出、`?` 提前返回、panic 三条路径
都不会把终端留在花屏状态。

**渲染合帧**：事件循环按需重绘，同一批输入先把事件队列吃完再画一帧，不会每个按键全量重画。

中文按**显示宽度**折行（`unicode-width`，宽字符两列），所以 CJK 不会挤破边框、光标列也准确。
折行分散在三处但各管一段：`view.rs` 的 `wrap()` 处理用户 / 工具原文，`markdown/wrap.rs`
处理 Markdown 的样式片段，`editor.rs` 自己算视觉行；三者都按显示宽度（CJK 两列）切。

## 模型层：能力 / 提供商 / 目录

三层各管一件事，**不可互换**：

| 层 | 回答的问题 | 住哪 | 例子 |
| --- | --- | --- | --- |
| **能力契约** | 怎么调用 | `harness-api/src/model/`：`Model`（公共身份）/ `LlmModel` / `DecisionModel` / `Embedding` | `complete(上下文) -> Reply`、`decide(state, 问题)`；`LlmModel` 另有 `options` / `configure` 供界面改运行参数 |
| **提供商** | 怎么装出来 | 契约在 `harness-api/src/provider/`（`Provider::kind` + `load(LoadSpec) -> ModelRef` + `ProviderService`（容器，服务身份 `harness:provider`，统一 `load(kind, spec)`）），实现在 `harness-core/src/provider/` 与 `harness-local/` | `deepseek` / `qwen` / `moonshot` / `zhipu` / `openrouter` / `ollama`（预设，共用基座）、`llama`（本地 llama.cpp 托管/外部）、`deepseek-messages`（Anthropic 兼容 Messages 协议族，见下文）、`bge` / `laya` / `qwen3-local`（本地进程内推理），以及**插件自带的**（示例插件注册了 `hello:plugin-llm`） |
| **目录** | 现在谁在位 | 契约在 `harness-api`、默认实现在 `harness-core/src/model/`，服务身份 `harness:model` | `harness:llm`、`harness:decision`、`harness:embedding` |

### 文本后端的四层（基座 / 方言 / 预设，都在 `harness-api`）

OpenAI 兼容的生成后端只有三处会变：端点、模型名、密钥从哪读；再加少量方言差异
（DeepSeek 的 `thinking`、llama.cpp 的模板参数）。所以它们被拆成四层，新增一家服务商
通常只加一行常量：

| 层 | 位置 | 职责 |
| --- | --- | --- |
| 预设 | `harness-api/src/chat/presets.rs` | `kind → 默认端点 / 模型 / 环境变量`，一行一个服务商 |
| 方言 | `harness-api/src/chat/dialect.rs` | 路径、鉴权头、请求附加字段、响应解码、探活 |
| 基座 | `harness-api/src/chat/mod.rs` | `Chat`：`complete = encode(消息, 工具) → post → decode` 的唯一骨架；`stream` 走 SSE（`stream.rs`），工具调用按分片归并 |
| 装载 | `Preset` 实现 `Provider`（同在 api 内） | 按配置覆盖预设默认值，装出 `Chat` |

`Preset` 同时是**数据**与**提供商**：每个预设是一个静态实例，`registry` 直接迭代 `PRESETS` 注册，
所以加一家服务商只改 `presets.rs` 一处。有方言差异（如 DeepSeek 的 `thinking`）才写一个
`Dialect` 实现；完全不同的后端（本地推理、私有协议）仍可绕过基座直接 `impl LlmModel`。

### Anthropic 兼容 Messages 协议族（`deepseek-messages`）

OpenAI 兼容族不是唯一的协议形状。第二套后端住在 `harness-api/src/chat/messages.rs`，
装出 `Messages`（`/v1/messages`），**与 `Chat` 并列**而不是方言扩展 —— 两族的请求顶层形状、
流式事件、工具调用形状都不同，塞进同一个 `Dialect` 会把它变成万能适配器。共用的是
`Transport` 与 `chat::images` 的图片预算投影。

| 项 | 值 |
| --- | --- |
| 提供商 `kind` | `deepseek-messages`（`harness-core/src/provider/messages.rs`） |
| 默认端点 | `https://api.deepseek.com/anthropic`（缺 `/v1` 时自动补，再拼 `/messages`） |
| 鉴权 | `x-api-key` + `anthropic-version: 2023-06-01` |
| 请求形状 | `system` 顶层字段、`messages[].content` 是 block 数组（`text` / `tool_use` / `tool_result`）；`max_tokens` 必填（缺省 8192） |
| 流式 | SSE：`message_start` → `content_block_start` / `content_block_delta`（`text_delta` / `thinking_delta` / `input_json_delta`）/ `content_block_stop` → `message_delta` → `message_stop` |
| 结束原因 | `end_turn` / `stop_sequence` → `stop`，`tool_use` → `tool_calls`，`max_tokens` → `length`（agent 循环按 OpenAI 口径判定） |
| 配置 | `models.llm.kind = "deepseek-messages"`；`params` 与 OpenAI 兼容预设同形（`apiKey` / `model` / `endpoint` / `reasoning` / `maxTokens`），另有 `images` / `files` / `maxImages` / `maxImageBytes`，密钥可用 `DEEPSEEK_API_KEY` / `HARNESS_API_KEY` |
| 图片 | 两种 `source`：`base64`（内联）与 `file`（`file_id`，需 `params.files: true`，见下）；`params.images` 缺省 `true`，关掉时按 OpenAI 族同一降级写 `[image omitted: ...]` |

**图片：base64 与 `file_id` 两条路**

- **默认 base64**：`{type:"image", source:{type:"base64", media_type, data}}`，与 OpenAI 族一样受
  请求级预算约束（`images::project` 先投影，超预算的最老图片换成文本占位）；
- **`params.files: true`**：先调 Files API 上传（`POST {root}/v1/files`，multipart），
  消息里写 `{type:"image", source:{type:"file", file_id}}`，请求体不再携带图片字节；
  额外带 `anthropic-beta: files-api-2025-04-14`。
  - 上传实现：`anon_harness/harness-api/src/chat/files.rs`，进程内缓存按
    `(media_type, 内容)` 去重 —— 同一张图只传一次，缓存到期前 1 小时重新上传（文件存活 7 天）；
  - 上传失败**直接报错**（不回退 base64）：开了这个开关就说明要它工作；不想依赖网络就把它关掉；
  - `encode`（纯编码、无网络）永远走 base64，只有 `complete` / `stream` 会先上传。

**其余边界**（遇到时明确报错或按注释降级）：

- thinking 签名回放**未做**：请求不发 `thinking`，历史里的 `reasoning_content` 不回放，
  `params.reasoning` 能写但当前不生效；
- `tool_addition` / `tool_removal` 等扩展 block 未接入。

**为什么不是给 `Dialect` 加钩子**：`Chat` 的 `wire.rs` 与 `stream.rs` 是 OpenAI 形状
（`choices[].delta` / `tool_calls` 平铺）；Messages 的 `content_block_delta` 与 `tool_use` block
是另一套事件模型。两族只在"SSE 分帧"这一层共用（`stream::read_sse`）。

### 本地 llama.cpp：两种形态

Qwen3-0.6B 是 GGUF 量化权重，推理在 llama.cpp（C++ SIMD）里，harness 只当 HTTP 客户端：

| 模式 | 谁起进程 | 端点 | 生命周期 |
| --- | --- | --- | --- |
| `managed: false`（默认） | 用户（systemd / 手动） | 配置里的固定端口 | 只探活 `/health` |
| `managed: true` | harness | 挑空闲端口后回填 | `prewarm` 异步拉起，宿主退出时 `shutdown_all` |

托管模式的两个关键约束：

- `prewarm` 是**异步**的：冷启动要几秒到几十秒，不能卡住装配与界面启动；`ready()` 在启动期表示
  "配置就绪、未被证伪"，`label()` 会标出"（启动中）/（启动失败，见 llama.log）"；
- 关停是**显式**的：模型是 `Box::leak` 的 `&'static`，`Drop` 不会跑。宿主用 `LocalBackendGuard`
  在退出时调 `shutdown_all()`；启动途中退出由状态机的 `stopped` 标志兜住，不留孤儿进程。

```text
装配期（一次）  config.json → ProviderService::load(kind, spec) → ModelRef → 目录登记
调用期（每次）  目录 get(key) → ModelRef 变体 → 能力 trait 方法        ← 不再经过提供商
```

提供商放在容器里而不是写死在代码里，插件才能在 `on_enable` 里自带一种后端（见下文）。
容器与 `ProxyService` / `ToolService` 同构：先进服务表，再登记内置件；覆盖会打印出源码来源。

- **提供商不在调用路径上**：否则每次调用都要过一次装载 —— 要么重复读权重，要么在提供商里藏缓存状态，两者都更糟。
- **目录里三个 canonical key 恒有默认件**：都是 `model/offline.rs` 的降级件（`harness:llm` / `harness:decision` / `harness:embedding`）。
  降级件的共同纪律是**只说不、不编造**：生成能力的降级件会让这一轮走失败路径（界面显示原因、上下文不新增助手消息），
  而不是编一段回显 —— 编出来的助手消息会被写进上下文，变成后续轮次里的假事实。
  所以 `get` 对这三个 key **永不返回 `None`**，调用方不必到处兜底。
- **模型一律进目录**，服务表只管服务（事件、模型目录本身、插件业务服务）。生成能力也是目录里的一条，
  与判别 / 向量平级 —— 加一个模型 = 加一个 `Provider` impl + 配置里写一行。
- `ModelRef` 是**统一句柄**（枚举），因为光有 `&dyn Model` 取不回能力方法，而 `Any` 向下转型跨 dylib 不可靠。
  它的变体变动属于 ABI 变更（见上文）。

### 本地进程内模型（`harness-local`）

不经 llama-server、不经 HTTP：candle 在本进程里跑权重。三类能力各一个提供商：

| `kind` | 模型 | 能力 | 权重目录 |
| --- | --- | --- | --- |
| `bge` | bge-small-zh-v1.5 | `Embedding` | `config.json` / `tokenizer.json` / `model.safetensors` |
| `laya` | Laya | `DecisionModel` | `encoder_config.json`（或 `encoder/config.json`）/ `rl_agent_config.json` / `tokenizer.json` / `model.safetensors` |
| `qwen3-local` | Qwen3-0.6B | `LlmModel` | `tokenizer.json` + 目录里的 `.gguf`（唯一那个，或由 `params.model` 指定） |

配置与远端后端同形，只是 `kind` 换成这三个：

```json
"models": {
  "embedding": { "kind": "bge", "dir": "~/Models/bge-small-zh-v1.5" },
  "decision":  { "kind": "laya", "dir": "~/models/laya-bundle", "params": { "maxLen": 2048 } },
  "llm":       { "kind": "qwen3-local", "dir": "~/models/Qwen3-0.6B-GGUF", "params": { "maxTokens": 512, "thinking": false } }
}
```

两个设计点：

- **加载是异步的**（`harness-local/src/state.rs` 的 `Slot`）：`Provider::load` 只校验目录并返回空壳，
  权重在 `Model::prewarm` 的后台线程里读。启动不会被 600 MB 级的权重卡住；`ready()` 表达
  "配置就绪、未被证伪"，加载失败才转 `false`，`label()` 里带失败原因。
- **未就绪降级**：`embed` / `decide` 返回 `None`（契约语义：调用方走规则层），生成返回错误。

各后端的取舍：

- `laya` 的 `params.maxLen` 是一次前向的 token 上限（缺省取 bundle 的 `max_len`，且不超过主干位置编码表），
  `params.truncate` 是 `tail`（默认）或 `head`。
- `qwen3-local` 的工具清单**不参与渲染**：本地 0.6B 没有 function calling。工具清单不是上下文消息，
  忽略不会损坏对话；但 `Message` 里真出现 `tool_calls` / `tool_call_id` 时仍然 `Fatal::Unsupported`。
  采样默认值见 `qwen3` 模块常量（温度 0.7 / top-p 0.9 / top-k 40 / 重复惩罚 1.1），
  都可用 `params` 覆盖，`params.seed` 可钉死随机种子。
- 三类都只依赖 `harness-api` 契约，不知道宿主存在；加一种本地模型 = 一个架构模块 + 一个静态 Provider。

### 插件怎么加后端

三条路，**都不需要碰宿主代码**：

1. **往目录里加模型**（模型已在手）：impl `LlmModel` / `DecisionModel` / `Embedding`，再
   `service::get::<dyn ModelService>()` 取目录、`register(key, ModelRef::…)`。示例插件就是这么做的
   （它接替 `harness:decision` 上的降级件，并验证 `Answers` 跨 dylib 的所有权路径）。
2. **自带一个提供商**（想让宿主按配置装载）：impl `Provider`，再
   `service::get::<dyn ProviderService>()` 取容器、`register(&PROVIDER, "<插件名>")`。
   之后用户在 `config.json` 里写 `{"kind": "<你的 kind>"}`，**宿主就会调用你的 `load`**，
   把 `dir` / `params` 交进来。
3. **接管整个目录**（非常规）：自己 impl `ModelService` 并注册 `harness:model`。

前两条的区别只在于**谁构造模型**：第 1 条是插件自己造，第 2 条是宿主按配置调插件去造。
示例插件（`harness-example-plugin`）两条都演示了。

**复用文本基座**（插件加一家 OpenAI 兼容服务商时）：不必自己实现传输与 `encode` / `decode` ——
`harness_api::chat::Chat` 已经提供了骨架，插件只写一个 `Dialect`（或直接用内置预设）：

```rust
use harness_api::chat::{Chat, ChatOptions, ChatSpec, Dialect, REMOTE_TIMEOUT};

struct MyDialect;

impl Dialect for MyDialect {
    // 只覆盖真正不同的那个钩子；路径 / 鉴权 / 解码默认就是 OpenAI 兼容行为
    fn extend_request(
        &self,
        body: &mut serde_json::Map<String, serde_json::Value>,
        _options: &ChatOptions,
    ) {
        body.insert("custom_flag".to_string(), true.into());
    }
}

let chat = Chat::new(ChatSpec {
    kind: "myllm",
    dialect: &MyDialect,
    endpoint: "https://api.example.com".to_string(),
    api_key: "sk-...".to_string(),
    model: "my-model".to_string(),
    options: ChatOptions::default(),
    timeout: REMOTE_TIMEOUT,
});

Ok(ModelRef::Llm(Box::leak(Box::new(chat))))
```

这也是把 `chat` 放在 api crate 而不是宿主的原因：宿主是 bin crate，插件依赖不到它。

```rust
// 插件侧：自带提供商（完整可编译版本见 harness-example-plugin/src/lib.rs）
struct MyProvider;

impl Provider for MyProvider {
    fn kind(&self) -> &'static str {
        "myplugin:llm"          // 带命名空间，避免与内置的 deepseek / llama 撞名
    }

    fn load(&self, spec: &LoadSpec) -> Result<ModelRef, LoadError> {
        // 参数是 **JSON 文本**：契约层原本零依赖，`chat` 模块引入了 serde_json；
        // 插件自己的参数仍在插件侧解析
        let params: MyParams = serde_json::from_str(&spec.params)
            .map_err(|error| LoadError::Params { reason: error.to_string() })?;

        // 权重后端用 spec.required_dir("myplugin:llm")? 取目录；远端后端不调用它
        Ok(ModelRef::Llm(Box::leak(Box::new(MyLlm::new(params)))))
    }
}
```

三个约定值得记住：

- `LoadSpec::params` 是 **JSON 文本而不是 `serde_json::Value`** —— `harness-api` 零第三方依赖，
  插件要结构化参数就自己依赖 `serde` / `serde_json`（宿主侧有 `provider::parse_params` 辅助）；
- 提供商注册在**服务表**（`harness:provider`），所以不需要给上下文加字段；
  表 key 就是 `kind`，同名覆盖并打印注册来源（插件可以接替内置的 `deepseek` / `llama`）；
  容器提供统一入口 `load(kind, spec)`，调用方不必先 `get` 再自己翻译「没有这个 kind」；
- `load` 里**不要 panic**：插件侧 panic 会穿过 `extern "C"` 边界终止宿主进程。

### 配置：`~/.harness/config.json`

```json
{
  "version": 1,
  "models": {
    "llm": { "kind": "deepseek", "params": { "model": "deepseek-flash" } }
  }
}
```

`decision` / `embedding` 槽位没有内置提供商：留空即使用降级件（只说不、不编造）；
插件注册了自己的 `kind` 后，把槽位写成那个 kind 即可。

本地 llama.cpp（外部常驻模式；`managed: true` 时 `endpoint` 被忽略，由运行期回填）：

```json
{
  "models": {
    "llm": {
      "kind": "llama",
      "dir": "/home/you/Desktop/Qwen3-0.6B-GGUF",
      "params": {
        "model": "Qwen3-0.6B-Q8_0.gguf",
        "managed": false,
        "endpoint": "http://127.0.0.1:8080",
        "ctx": 8192,
        "reasoning": "high"
      }
    }
  }
}
```

- `version` 是**配置格式版本**（当前 `1`）：宿主拒绝比它新的文件（不猜、不迁移、不覆盖）；
  没有这个字段的旧文件按当前版本处理。改配置形状时 +1，并在 `config::parse_config` 里补一条迁移。
- 键是**能力槽位**（`llm` / `decision` / `embedding`）；值是 `kind`（提供商名）+ `dir`（权重后端需要）+ `params`（各提供商自己解释）。
- `dir` **可省**：远端后端没有权重目录；需要它的后端会在装载时报"缺 dir"，而不是让所有后端都被迫填一个无意义的路径。
- **密钥走环境变量**（`DEEPSEEK_API_KEY` / `HARNESS_API_KEY`），配置文件里不必写（它可能进版本库）。
- **推理档位**：`params.reasoning` 取 `off` / `low` / `high` / `max`（也认 `true` / `false`，缺省 `high`）；
  环境变量回退用 `HARNESS_REASONING`。DeepSeek 映射成 `thinking.type` + `reasoning_effort`，
  llama.cpp 只有开关（`chat_template_kwargs.enable_thinking`，非 `off` 即开）。
- **输出上限**：`params.maxTokens`（环境回退 `HARNESS_MAX_TOKENS`）；不写就交给服务端默认值。
- **运行时改**：这两项在 TUI 里也能改（`Ctrl+P` → 模型参数），装配值只是初始值，改完立即生效。
- **收不收图片**：预设按模型规则给默认值（`deepseek-flash` 收图，`deepseek-v4-pro` 与其它预设默认不收），
  `params.images` 可显式覆盖（`true` / `false`）；环境变量回退路径用 `HARNESS_IMAGES=1/0` 覆盖。
  不收图时工具不读图、请求里也不会出现图片部件。
- **图片请求预算**：`params.maxImages`（默认 50）与 `params.maxImageBytes`（默认 20 MiB，base64 后）
  限制**一次请求**带多少图；超限时最老的图片被换成文本占位（见「多模态：图片进请求」）。
  写 `0` 表示一张都不带。
- 首次运行生成模板，**已存在就绝不覆盖**；读不懂时报错，而不是拿模板盖掉用户写的东西。
- 装配前做**能力校验**：把判别模型写进 `llm` 槽位会被明确拦下，而不是静默到调用期才炸。
- 生成后端的回退链：**配置的 `llm` 槽位 → 环境变量 → 目录里的降级默认件**（配了密钥就能聊，显式配置仍可覆盖；什么都没配时提交会明确报缺后端）。

沙箱段（与 `models` 平级，旧配置没有这一段也能读，全部走默认值）：

```json
{
  "sandbox": {
    "mode": "workspace-write",
    "workspace": "workspace",
    "additionalWritableRoots": [],
    "readDeny": [],
    "audit": true,
    "exec": { "backend": "auto", "timeoutMs": 30000, "outputKb": 256 }
  }
}
```

- `mode`：`read-only` / `workspace-write`（默认）/ `danger-full-access`；
- `workspace`：相对路径相对数据目录（模板写 `workspace`，所以 `HARNESS_HOME` 也能正确生效）；
- 额外可写根必须存在、是目录、不是符号链接；`readDeny` 默认空（读全开）；
- `exec.backend`：`auto` / `bwrap` / `landlock` / `windows-acl`；`timeoutMs` / `outputKb` 是**上限**，调用方只能收紧。

系统提示段（可选，旧配置没有这一段也能读）：

```json
{
  "prompt": { "agent": "coder" }
}
```

- `agent` 选 `~/.harness/agents/<name>.md`；不配时读 `HARNESS_AGENT`，都没有就用 `default`；
- 包名规则与文件加载同源（`pack::valid_name`）：写错会在启动时报配置错误，而不是静默退回 `default`。

#### 配置的代码分层

**文件系统在 `harness-api`，配置结构在 `harness-core`** —— 这是两件不同的事，
分开放才能让插件将来直接复用文件系统，而不必依赖宿主的配置结构。

| crate / 文件 | 职责 |
| --- | --- |
| `harness-api/src/config/` | **配置文件系统**（独立系统，不依赖宿主也不依赖插件）：`FileSpec`（身份 + 相对路径 + 类型 + 首次生成内容）、`FileManager`（声明即登记 + 首次生成不覆盖 + 原子写 + 命名空间隔离）、`FileError` |
| `core/config/files.rs` | 根路径解析（`HARNESS_HOME` → `HOME` → `USERPROFILE`）+ 全局 `FileManager` + **宿主条目声明**（`WORKSPACE` / `AUDIT_LOG` / `LOGS` / `HARNESS_LOG`） |
| `core/config/{models,sandbox,exec,prompt}.rs` | 各段：形状、默认值、校验 |
| `core/config/template.rs` | 模板生成（形状来自 `Default`，说明来自 `Section::COMMENT`） |
| `core/config/mod.rs` | `Config` 门面：在文件系统上加载配置，`open()` 一次完成 |

`FileManager` 的归属规则：命名空间 `harness` 的文件在数据目录根下；其他命名空间（插件）
落在 `plugins/<命名空间>/`。路径越界（绝对路径、`.` / `..`）被 `InvalidPath` 拒绝 ——
归属由身份的命名空间决定，插件写不到别人的地盘。

三条纪律：

1. **读出来的配置就是校验过的配置**：`Config::open` 依次做「解析 → 版本闸门 → 形状校验」，
   取值问题**一次列全**（不是只报第一个）后拒绝启动；业务侧只再做自己那层的落地检查。
2. **消费方只接自己那段**：`PolicyResolver::from_config(config.sandbox(), root)`、
   `ExecutionSettings::from_config(config.exec())`、`provider::assemble(config.models(), …)`。
   整份 `AppConfig` 只在 `main.rs` 的装配点出现一次 —— 加一段配置时，编译错误只落在装配点。
3. **布局只有 `FileManager` 一个来源**：运行期不再读环境变量；日志路径从布局取，
   写入由日志系统（`core/logging`）自己做，不再有 `configure_diagnostics` 那类注入接口。

配置写错时宿主一次列全再退出（实测输出）：

```text
[12:00:00] [ERROR] [host] 配置取值不合法（/home/u/.harness/config.json）：
  - models.llm.kind：kind 不能为空：每个槽位都要写明提供商名
  - sandbox.exec.backend：取值非法（magic）；可选：auto / bwrap / landlock / windows-acl
  - sandbox.exec.timeoutMs：必须大于 0（毫秒）；不写就用默认值
```

路径能否落地（存在、是目录、不是符号链接）属于**装配期**的检查，同样一次报全：
`PolicyResolver::from_config` 会把每个坏条目都列出来，而不是遇到第一个就返回。

## 数据目录：`~/.harness`

harness 的运行时数据放在用户家目录下的 `.harness/`，与主模块的 `.personai/` 并列：
两个模块连数据目录都不共用，可以同时跑、互不干扰。

解析顺序（`harness-core/src/config/files.rs`）：

| 次序 | 来源 | 用途 |
| --- | --- | --- |
| 1 | `HARNESS_HOME` | 显式覆盖：测试不碰真实家目录，同机也能并存多份数据目录 |
| 2 | `HOME` | Unix 默认 |
| 3 | `USERPROFILE` | Windows 默认 |

三者都没有时返回结构化错误（`ConfigError::NoHome`），宿主打印可操作的提示后退出，**不 panic**。
家目录的 `~` 展开只认 `HOME` / `USERPROFILE`，**不认** `HARNESS_HOME`（那是数据目录覆盖）。

### 布局（唯一声明处：`core/config/files.rs`）

| 常量 | 路径 | 内容 | 何时出现 |
| --- | --- | --- | --- |
| `Config` 内部 spec | `config.json` | 系统配置（见上） | 首次运行 |
| `WORKSPACE` | `workspace/` | `workspace-write` 的默认写入边界 | 首次运行 |
| `AUDIT_LOG` | `sandbox/fs.jsonl` | 沙箱变更审计（`sandbox.audit` 打开时） | 启动时 |
| `HARNESS_LOG` | `logs/harness.log` | 宿主 + 插件 + TUI 诊断的统一日志 | 启动时（控制台在进 TUI 前关掉） |
| `AGENT_DEFAULT` | `agents/default/AGENT.md` | 默认 agent 提示词（种子，编译自 `harness-core/resources/prompts/`） | 目录首次创建时 |
| `CHARACTER_DEFAULT` | `characters/default/CHARACTER.md` | 默认表达风格（种子） | 目录首次创建时 |
| `SKILL_DEFAULT` | `skills/default/SKILL.md` | 默认任务流程（种子） | 目录首次创建时 |
| `LOGS` | `logs/` | 本地后端服务日志的目录 | 用到本地后端时 |
| 本地后端日志 | `logs/llama-server-*.log` | `llama-server` 子进程的 stdout/stderr（输出重定向，由 provider 自己命名） | 托管后端启动时 |
| 插件命名空间 | `plugins/<命名空间>/…` | 插件自己的条目（由 `FileManager` 按命名空间隔离） | 插件登记时 |

**没有清单文件**：数据目录不需要「标记文件」——配置自己的 `version` 就够了，
目录归属由 `HARNESS_HOME` 决定（用户显式指定的路径就按它用）。少一个文件、少一套校验、少一份状态。

目录是**懒创建**的：根目录在打开时建，其余目录在第一次真正写文件时由 `FileManager` 建。

## 写一个插件

```rust
use harness_api::NamespacedKey;
use harness_api::plugin::{LogLevel, Plugin, PluginContext, PluginMeta};
use harness_api::service::{self, ServiceInterface};

/// 服务接口：身份挂在 `dyn` 类型上（命名空间 + 接口名），实现类型不参与服务表。
pub trait GreeterService {
    fn greet(&self, who: &str) -> String;
}

impl ServiceInterface for dyn GreeterService + 'static {
    const NAME: NamespacedKey = NamespacedKey::new("hello", "greeter");
}

struct SimpleGreeter;                      // 实现：只写业务逻辑

impl GreeterService for SimpleGreeter {
    fn greet(&self, who: &str) -> String {
        format!("你好，{who}")
    }
}

static GREETER: SimpleGreeter = SimpleGreeter;

struct HelloPlugin;                        // unit struct：宏要把它放进 static

impl Plugin for HelloPlugin {
    const PLUGIN_META: &'static PluginMeta = &PluginMeta {
        name: "hello",
        depends: &[],
        soft_depends: &[],
    };

    fn on_load(&self) {                    // 可省略：默认实现为空
        self.context().log(LogLevel::Info, "on_load：上下文已就绪");
    }

    fn on_enable(&self) {
        let context = self.context();      // 等价于 this.getLogger() / this.getServicesManager()
        if !service::register::<dyn GreeterService>(context, &GREETER) {
            context.log(LogLevel::Error, "on_enable：greeter 服务注册被拒");
            return;
        }
        // 真实场景里是另一个插件依赖同一份接口包来取用它
        let text = unsafe { service::get::<dyn GreeterService>(context) }
            .map(|greeter| greeter.greet("世界"));
        context.log(LogLevel::Info, &format!("on_enable：greeter 已就绪，试调用 → {text:?}"));
    }

    fn on_disable(&self) {
        self.context().log(LogLevel::Info, "on_disable：插件已停用");
    }
}

harness_api::export_plugin!(HelloPlugin);  // 唯一必须写的一行
```

`context` 只在 `on_load` 传入，且**保存由框架完成**：插件在任何生命周期里都能用
`self.context()` 取到（等价于 Bukkit 里 `this.getLogger()` 那种实例方法）。
要留到生命周期之后用（监听器、后台线程），`self.context().clone()` 一份即可（内部是 `Arc`）。

三条硬要求（漏任何一条都跑不起来）：

1. `Cargo.toml` 必须声明 `[lib] crate-type = ["cdylib"]` —— 默认 rlib 不产出 `.so`，宿主无从 `dlopen`；
2. 插件类型写成 **unit struct**，并在末尾调用 `export_plugin!` —— 否则库里没有 `plugin_entry`；
3. 生命周期里**不要留下会 panic 的代码**（如 `todo!()`）：虽然 panic 被隔离、进程不崩，
   但该插件等于永远启用失败。

完整可运行示例见 `harness-example-plugin/`。

## 构建与运行

```bash
# 构建（在仓库根执行）
cargo build --manifest-path anon_harness/Cargo.toml

# 跑一遍加载链路（无需网络与密钥；`__none__` 是未注册的启动方式）
cargo run --manifest-path anon_harness/Cargo.toml -p harness-core -- __none__
```

宿主当前加载固定路径的示例插件产物（`target/debug/libharness_example_plugin.so`，
Windows 上是对应的 `.dll`，由 `DLL_PREFIX` / `DLL_SUFFIX` 拼出），日志依次是：
数据目录 / 配置 → 沙箱 → 内置代理与内置工具 → 插件名 → `on_load` → `on_enable`
（插件注册服务、代理、模型）→ 模型装配 → 启动代理。

需要在 IDE 中单独打开时直接打开 `anon_harness/Cargo.toml`；仓库根的项目已注册该 workspace。

## 包（character / skill）

`~/.harness/` 下三个目录，一个加载器。**一个包 = 一个目录**（格式参照 opencode / dsh 的 skill 规范）：

```text
agents/<name>/AGENT.md          agent：规则与约束；保留给用户/配置，模型不可激活
characters/<name>/CHARACTER.md  character：表达风格（语气、命名、注释、格式、正反例）
skills/<name>/SKILL.md          skill：任务流程（步骤、检查清单、模板）
```

目录名就是包名，正文在 kind 对应的主文件里（主文件名大小写不敏感）；目录里的**其它文件**
是包自己的资料（清单、脚本、模板），模型激活后用 `read_file` 按需读，结果里会带上包目录。
front matter 全部可选：

```text
---
name: rust-review            # 缺省取目录名
description: Rust 惯用风格    # catalog 里给模型看的那句话（选择依据）
applies: *.rs, *.toml        # 只作 catalog 提示，不强制
---
正文……
```

- 身份是 `(kind, name)`：不同 kind 可以同名，同 kind 同名覆盖并打印来源。
- `description` 进 catalog（`- [skill] rust-review — Rust 惯用风格（适用于 *.rs、*.toml）`），
  模型据此决定要不要激活；没写时取正文第一行。
- 会话开始组装 system（agent 规则 + character / skill catalog）；模型用
  `use_pack({ "kind": "character" | "skill", "name": "…" })` 激活，正文作为工具结果进入上下文。
  同一 kind 后激活者覆盖先前者。
- **agent 包不进 catalog**，`use_pack` 的 `kind` 枚举也不含 agent —— 约束不能由模型自己选择或关闭。
  用户用 `config.json` 的 `prompt.agent` 指定 `agents/<name>/AGENT.md`，不配时读 `HARNESS_AGENT`，
  两者都没有用 `default`；显式选择找不到时告警并回退 `default`（TUI 选择器仍未做）。
- 加载失败（目录里没有主文件、非法包名、空正文、未闭合 front matter）只告警跳过，不影响宿主启动；
  目录下遗留的扁平 `<name>.md` 是旧格式，发现即告警跳过。
- 已知限制：只能靠后激活覆盖，没有显式卸载；不做按路径自动触发；没有 token 预算裁剪；
  不支持 `SKILL.md` 的 `whenToUse` / `disable-model-invocation` 之类的扩展字段（未知键忽略）。

## 提示词（目录即类别）与系统提示服务（`harness:prompt`）

**宿主代码里没有提示词文本。** 三类提示词各归一个目录，互不混用：

| 目录 | 类别 | 回答的问题 | 生效方式 |
| --- | --- | --- | --- |
| `~/.harness/agents/<name>/AGENT.md` | agent | 你是谁、守什么纪律、怎么用工具 | 选中一个（`prompt.agent` → `HARNESS_AGENT` → 缺省 `default`），自动进 system |
| `~/.harness/characters/<name>/CHARACTER.md` | character | 怎么表达（语气、格式、正反例） | 进 catalog，模型用 `use_pack` 激活 |
| `~/.harness/skills/<name>/SKILL.md` | skill | 怎么完成某类任务（步骤、清单、模板） | 进 catalog，模型用 `use_pack` 激活 |

### 默认提示词种子

首次运行（或目录被整个删掉后）宿主会**创建目录并写入一份默认提示词**，
内容编译自源码仓库的 `anon_harness/harness-core/resources/prompts/`（`include_str!` 编进二进制，运行时不需要附带文件）：

```text
harness-core/resources/prompts/agents/default/AGENT.md          →  ~/.harness/agents/default/AGENT.md
harness-core/resources/prompts/characters/default/CHARACTER.md  →  ~/.harness/characters/default/CHARACTER.md
harness-core/resources/prompts/skills/default/SKILL.md          →  ~/.harness/skills/default/SKILL.md
```

判断单位是**目录**，不是文件（`FileManager::seed`）：

- 目录不存在 → 建目录 + 写默认文件；
- 目录存在 → 什么都不做。**删掉某个默认文件就是「我不用这份默认提示词」**，下次启动不会被写回来。
- 文件里的内容宿主不校验、不改写：写得怎么样是你的事，改完重启生效。

### 编写规范

三类提示词是三种文体，别互相抄（完整规范见下节「[提示词编写规范](#提示词编写规范)」）。
front matter 的建议字段：`name`（缺省取目录名）、`description`（进 catalog 的一句话说明，≤120 字符；
旧名 `summary` 仍认）、`applies`（可选）。

**迁移**：旧版把默认提示词写成 `agents/default.md` 这样的扁平文件，现在是
`agents/default/AGENT.md`。种子的判断单位仍是**目录**，所以已经有旧目录的机器不会自动生成新布局 ——
删掉旧的扁平文件（或整个 kind 目录）重启即可重新生成；想保留内容就手动搬进 `<name>/<主文件>`。

### 系统提示怎么拼（`harness:prompt`）

提示是**派生状态**：会话开始时组装一次，之后包正文由 `use_pack` 追加进历史。
组装材料分两类 —— 宿主动态产出的块，和静态的**段**（section）：

| 槽位 | 内容 | 谁能进 |
| --- | --- | --- |
| `agent` | `agents/` 里选中的包正文 | 宿主 + 插件段（随后） |
| `rules` | **只有插件段** —— 宿主不写任何文本 | 插件 |
| `catalog` | character / skill 清单 + `use_pack` 说明 | 宿主 + 插件段（随后） |
| `extra` | 其他补充 | 插件（主要去处） |

规则：

- **拼接归宿主**：槽位顺序（`PromptSlot::rank`）、块之间空一行、标题渲染成 `## 标题` 都在
  `harness-core/src/prompt`，插件只提供正文，改不了顺序与分隔。
- **保留名**：`agent` / `catalog` 是宿主自己渲染的两块，插件注册同名段会被拒并告警 ——
  提示里标着 agent 的那一块，就必须真的是宿主从 `agents/` 取来的正文。
  保留名只挡「按段占名」：整个 `harness:prompt` 容器仍可按服务表优先级接替（所有默认件的通用规则）。
- **非保留名同名替换**：与 tool / pack 容器一致，替换原位置并打出「谁覆盖了谁」。
- **全空就是空**：三个目录都没有可用内容时 system 就是空串（或只剩插件段），宿主不塞兜底文案。
- **选择入口**：`config.json` 的 `prompt.agent` 优先，其次 `HARNESS_AGENT`，都没有用 `default`；
  显式选择找不到时告警并回退 `default`，`default` 也不存在就静默不用 agent 规则。
  启动时解析一次写进容器（`PromptService::set_agent`），此后 TUI 之类也能改。
- **可观测**：`HARNESS_LOG=debug` 会把组装出的 system 全文写进日志，平时只留一行摘要
  （字符数 / 块数 / 段数 / catalog 行数 / agent 名）。
- **已知限制**：只在会话开始时组装，会话中途新登记的包不会进 catalog；没有 token 预算裁剪；
  段顺序与槽位集合不开放给配置；character / skill 的 `default` 不会自动生效（要模型激活）。

### 提示词编写规范

三类文件都是 Markdown + front matter，但**文体不同**：agent 写约束，skill 写流程，character 写风格。
以下规范参考 [OpenCode 的 agent / skills 约定](https://opencode.ai/docs/en/skills/)（front matter 的
`description` 决定「模型能不能选对它」）与本项目 DSH 的分段式系统提示（有序、分节、单一职责）。

三条通用要求：

1. **一句话能被选中**：`summary` 要具体到「什么任务该用它」，不要写「提供帮助」。
2. **每条都可核对**：写「交付前跑 X 命令」，不写「注意质量」；能举反例的就举反例。
3. **不重复宿主契约**：工具边界、沙箱、审批由宿主保证，别在提示词里重新定义（写了也改不动行为）。

| | agent | skill | character |
| --- | --- | --- | --- |
| 视角 | 第二人称「你是…」 | 祈使句「先…再…」 | 祈使句 + 正反例 |
| 骨架 | 身份 → 目标 → 工作纪律 → 工具约定 → 边界 | 适用场景 → 步骤（有序） → 检查清单 → 交付模板 | 语气 → 格式 → 示例（正/反） → 不要做 |
| 长度 | 20–40 行，宁短勿长 | 30–60 行，步骤可执行 | 15–30 行，例子比形容词有用 |
| 常见错误 | 把流程写进 agent（该进 skill） | 写成散文，没有可勾的检查项 | 用形容词代替示例 |

三类骨架（照它写就不会串味）：

```text
agents/x.md          characters/x.md        skills/x.md
---                  ---                    ---
summary: …           summary: …             summary: …
---                  ---                    ---
你是…                ## 语气                ## 适用场景
## 目标                - 结论先行…             - 什么时候用
## 工作纪律          ## 格式                ## 步骤
## 工具约定          ## 示例                 1. …
## 边界                - 反例 / 正例         ## 检查清单
                     ## 不要                ## 交付模板
```

## 工具：`harness:tool` 与内置工具

模型可调用的动作按名字登记在 `harness:tool`，容器只维护表与转发；插件登记同名工具即可接替。
宿主内置七个：

| 工具 | 做什么 | 走哪个服务 |
| --- | --- | --- |
| `read_file` | 读 UTF-8 文本，一次一个带行号的窗口 | `harness:fs` |
| `write_file` | 整体覆盖写，父目录按需创建 | `harness:fs` |
| `edit_file` | 局部替换一段文本（命中必须唯一，或显式 `replace_all`） | `harness:fs` |
| `use_pack` | 按 `(kind, name)` 激活 character / skill | 只读包目录 |
| `page_render` | 把本地 HTML / SVG 离屏渲染成 PNG，默认用系统默认程序打开 | `harness:fs` + `harness:exec` |
| `run_command` | 在沙箱里执行一次程序，回 stdout / stderr / 退出状态 | `harness:exec` |
| `read_image` | 读本地图片，交给支持视觉的模型查看 | `harness:fs` |

### `page_render`（离屏渲染 / 截图）

形状对齐 dsh 的 `office_render`：工具只做参数校验、输入读取与结果整理，渲染交给浏览器自己完成。

- **静默**：`--headless=new`，没有窗口、不抢焦点 —— 渲染不打扰用户当前的操作；
  `HOME` / `XDG_*` 全部指到临时目录，不读也不写用户自己的浏览器数据。
- **真实渲染**：页面 JS 真实执行，SVG 真实渲染；`viewports` 给视口，`scale` 给设备像素比。
- **对照证据**：`reduced_motion` 强制 `prefers-reduced-motion: reduce`；`at_ms` 把动画 / 过渡定格到
  指定毫秒（注入脚本暂停全部动画并统一 `currentTime`，不覆盖各动画原有的延迟；SMIL 走
  `pauseAnimations` / `setCurrentTime`）。
- **产物**：`<workspace>/renders/<源主名>/<宽>x<高>[-s<scale>][-rm][-t<at_ms>].png`，同参数重跑覆盖。
- **随结果带图**：当前模型路线收图时，产物字节随结果返回（最多 4 张、单张 8 MiB、合计 16 MiB），
  模型能直接看到画面；超限的图跳过并在文本里说明。
- **给人看**：默认 `open: true`，经 `harness:exec` 用系统默认程序打开产物
  （`xdg-open` / `open` / `cmd /c start`）；打开失败只追加告警，不让渲染失败。
- **上限**：一次最多 6 个视口；单张 8 MiB 像素（宽 × 高 × scale²）、8192 边长、32 MiB 字节，
  超限报错而不是截断。
- **路径**：`input` 只认工作区相对或绝对路径下的 `.html` / `.htm` / `.svg`，读取走 `harness:fs`
  （围栏与读拒绝名单生效）；临时渲染页与 chromium profile 在平台临时区，调用结束即清理。
- **边界**：只截视口，不做整页（整页要 `captureBeyondViewport`，属后续 CDP 方案）；
  结果只回路径与尺寸，模型看不到像素（多模态契约是另一条任务）。

### `run_command`（命令执行）

形状对齐 dsh 的 `bash`：执行一次程序，把 stdout / stderr 与退出状态如实带回。

- **argv 直通**：`program` + `args` 直接进 `ExecRequest`，不经过 shell；要管道 / 重定向就自己
  `program: "bash", args: ["-c", "..."]`（Windows 用 `cmd /c`）。
- **环境全量给出**：只带宿主 `PATH` / locale 与临时区 `HOME` / `TMPDIR`，`env` 追加或覆盖；
  宿主其它变量（尤其凭据类）不传给命令。
- **结果**：输出体 → `[stderr]` → `[timed out]` / `[killed by signal]` / `[exit code: N]`；
  非零退出、超时、信号都**不是**工具失败；只有命令没跑（后端不可用、spawn 失败、沙箱拒绝）才是失败。
- **上限**：`stdin` ≤ 64 KiB；`timeout_ms` 只可能被 `sandbox.exec.timeoutMs` 收紧；
  输出上限用执行配置（默认每流 256 KiB），只保留**前缀**，超限时明确标记。
- **审批**：与 `write_file` 同一道 TUI 授权弹窗（`tool::requires_approval`）。
- **边界**：`cwd` 必须存在且是目录，相对路径按工作区解析；命令在沙箱内运行，
  越界写由执行后端拒绝（命令会看到 `Read-only file system` 之类的错误）。

### 多模态：图片进请求

图片走的是"canonical 消息带图 → 编码器按路线投影"这一条：

- **契约**：`Message.images: Vec<ImagePart>`（`ImagePart` = 媒体类型 + 字节 + 给模型看的 label）；
  `ToolOutcome::Ok { text, images }`；`LlmModel::accepts_images()` 声明路线能力；
  `ToolContext.accepts_images` 让工具自己决定要不要读图。
- **进请求**：纯文本消息仍是字符串；带图消息编码成内容数组
  `[{type:"text"},{type:"image_url",image_url:{url:"data:image/png;base64,..."}}]`。
  OpenAI 兼容协议的 `role:"tool"` 内容只收字符串，所以工具结果的图片在**整批工具结果之后**
  补一条 `user` 消息承载（多个工具调用的图合并成一条，避免插在 tool 消息中间）。
- **降级**：路线不收图时丢弃图片并在正文写 `[image omitted: this model route does not accept images]`，
  不报错、也不静默丢数据。
- **路线能力**：预设按模型规则默认（`deepseek-flash` 收图、`deepseek-v4-pro` 不收），
  `params.images` 显式覆盖，环境回退用 `HARNESS_IMAGES=1/0`；不收图时走上面的文本占位降级。
- **单图上限**：8 MiB；`page_render` 单次结果最多 4 张、合计 16 MiB。不做解码缩放 / 转码
  （不引图片依赖），大图靠调用方控制视口与 scale。
- **请求预算（旧图 offload）**：图片挂在历史上常驻，而每次请求都会把它们重新编码进请求体；
  没有上限时长会话迟早撞上服务端 / 网关的请求体上限，之后**每一次**请求都失败。
  所以编码前先按路线预算投影一次（`chat::images`）：保留的图片超限时，**最老的先被挤掉**，
  在该消息正文末尾追加一行占位
  `[image omitted to fit the request image budget: "<label>" (<mime>, <size>); call read_image to view it again]`，
  模型仍知道那里曾有图，需要时用 `read_image` 重读。投影只影响这一次请求，**不改历史**。
  - 两个上限都是**实发形状**：协议里图片是 `data:` URL，字节记账按 base64 长度算；
  - 默认 50 张 / 20 MiB（base64 后），配置 `params.maxImages` / `params.maxImageBytes` 覆盖，写 `0` 表示一张都不带；
  - 移除量按量子向上取整（默认张数 10、字节 1 MiB）：一次溢出顺带清掉同一量子内的其余图片，
    请求前缀因此不会每加一张图就重写一次。
- **不做的部分**：附件库 / 持久化、历史回放、TUI 渲染图片、用户粘贴图片、本地 llama 视觉；
  图片缩放 / 转码（像素级压 token）**未做**。`file_id` 引用已有落点：
  `deepseek-messages` 后端在 `params.files: true` 时走 Files API（见「Anthropic 兼容 Messages 协议族」）；
  OpenAI 兼容 `/chat/completions` 的 `image_url` 本身不收 `file_id`。

## 沙箱（文件围栏与程序执行）

两条能力线，两个服务身份：

| 能力 | 服务 | 提供者 | 边界性质 |
| --- | --- | --- | --- |
| 文件读写 / 变更 | `harness:fs` | 宿主内置 `FsHub` | 进程内策略检查（围栏） |
| 程序执行 | `harness:exec` | 宿主内置 `core/sandbox/exec` | 内核边界（bwrap / Landlock） |

- 策略 `SandboxPolicy` **逐调用携带**：`read-only` / `workspace-write`（默认）/ `danger-full-access`；
- 只有变更受围栏，读默认全开（可选 `readDeny`）；可写根 = 工作区 + 额外根 + 平台临时区，
  由 `harness_api::sandbox::writable_roots` **单一真源**派生，fs 与 exec 不会约束到不同根；
- 执行后端链：Linux `bwrap → Landlock`；Windows 首版是 fail-closed 骨架；没有后端时命令**绝不执行**；
- 配置在 `~/.harness/config.json` 的 `sandbox` 段；审计写 `sandbox/fs.jsonl`（只记变更，不记内容）。

完整设计、威胁模型与落地记录见 [沙箱系统](/sandbox)。

## 与主模块的边界

| 事项 | 现状 |
| --- | --- |
| 通信方式 | **待定**（候选：子进程 stdio JSON-RPC、本地 HTTP、原生扩展） |
| 契约位置 | `anon_harness/harness-api/src/lib.rs` 的 `ABI_VERSION`（**开发阶段固定为 `1`**）—— 它是**整个跨 dylib 契约**的版本，不只属于某个模块 |
| 启动方式 | 待定，主模块暂不在启动流程中拉起 harness |
| 当前耦合 | 无。两侧互不导入源码，可独立构建运行 |

契约变更时需要同步更新：本文件的边界表、`docs/project-structure.md` 的顶层模块表、
`README.md` 的目录结构、工作空间 `info.md` 的架构图与 `index.md` 的同步规则。

## 当前进度

| 能力 | 状态 |
| --- | --- |
| 跨 dylib 契约（边界类型、生命周期、元数据 getter、契约版本） | **已完成**，链路已跑通 |
| 插件加载器（`dlopen`、版本校验、逐插件容错） | **已完成**（按固定列表加载示例插件；目录扫描与依赖编排未做） |
| 服务（类型擦除句柄、接口即 key、`NamespacedKey` 身份） | **已完成**（宿主提供九个默认件：`harness:event`、`harness:model`、`harness:provider`、`harness:fs`、`harness:exec`、`harness:tool`、`harness:proxy`、`harness:pack`、`harness:prompt`；都可被插件接替） |
| 事件（`EventId` 派生自类型全路径、取消位、监听器、`harness:event` 服务） | **已完成**：事件本身就是一个服务，宿主提供默认实现；内置 9 个 agent 对话事件；监听器累积、按优先级与注册序派发 |
| 模型层（能力契约 / 提供商 / 目录） | **已完成**：`LlmModel`（生成）+ `DecisionModel`（判别）+ `Embedding`（向量）三层契约；提供商 `deepseek` 等六个预设（共用 `chat` 基座）、`llama`（本地，托管/外部两形态）、`bge` / `laya` / `qwen3-local`（本地进程内，candle）；目录 `harness:model` 挂 `harness:llm` / `harness:decision` / `harness:embedding` 三个 canonical key；配置见 `~/.harness/config.json` |
| 提供商契约与容器（插件可自带后端） | **已完成**：契约在 `harness-api/src/provider/`，容器是服务 `harness:provider`（key = `kind`，同名覆盖、带注册来源）；统一入口 `load(kind, spec)`；内置件由宿主经服务表登记（预设 + llama），装配器不再直连静态容器。示例插件注册了 `hello:plugin-llm` 并实测装配到 |
| 文本后端基座（`chat`：传输 / wire / 方言 / 预设 / 流式） | **已完成**：`Chat` 给出 `encode(消息, 工具) → post → decode` 与 SSE `stream` 唯一骨架；六个 OpenAI 兼容服务商只加预设常量；推理档位（`Reasoning`）与 `max_tokens` 走通用选项、DeepSeek 的 `thinking` + `reasoning_effort` 在方言里；新增服务商只加预设/方言，不动 ABI |
| Anthropic 兼容 Messages 协议族（`deepseek-messages`） | **已完成（图片含两种 source）**：`Messages` 后端（`/v1/messages`：`system` 顶层、block 数组、`tool_use` / `tool_result`、SSE `content_block_delta`、`x-api-key` + `anthropic-version`）；`stream::read_sse` 与 OpenAI 族共用分帧；图片支持 `base64` 与 `file_id`（`params.files: true` 时先走 Files API 上传，`chat::files` 带进程内缓存）；`params.images` 默认开。thinking 签名回放**未做** |
| 本地 llama.cpp 后端（GGUF + llama-server） | **已完成**：外部常驻（探活 `/health`）与托管（挑空闲端口、异步 `prewarm`、显式 `shutdown_all`）两种形态；`chat_template_kwargs` 关思考；真实 0.6B 权重实测拉起/就绪/调用/回收 |
| 生成后端接入（OpenAI 兼容，含 DeepSeek） | **已完成**：上下文快照进、回复出；**SSE 流式增量**（正文 / 推理内容）与**工具调用**（分片归并）可用；`finish_reason` 当数据处理；无后端时走降级件并报出原因。自动重试**未做** |
| 工具服务（`harness:tool`：契约 / 容器 / 内置工具） | **已完成**：`Tool`（name / description / parameters / execute）+ `ToolService`（登记 / 取用 / 排序清单）；宿主登记 `read_file` / `write_file` / `edit_file` / `use_pack` / `page_render` / `run_command` / `read_image`，文件访问一律走 `harness:fs`，`page_render` / `run_command` 另经 `harness:exec`；模型请求随 `tools` 下发。`write_file` / `edit_file` / `run_command` 执行前走 TUI 授权（`tool::requires_approval`） |
| 多模态（图片进请求） | **已完成**：`Message.images` + `ImagePart`、`ToolOutcome` 带图、`ToolContext.accepts_images`、`LlmModel::accepts_images()`；OpenAI 兼容 wire 用内容数组 + `image_url` data URL，工具结果图片在整批结果之后补 `user` 消息；路线不收图时降级成文本占位；由 `params.images` 声明路线能力；**请求级图片预算**（`chat::images`）把超预算的最老图片投影成占位，默认 50 张 / 20 MiB，可按路线配置。附件库 / 缩放转码 / 持久化**未做** |
| 包服务（`harness:pack`：character / skill / agent） | **已完成**：契约 `PackKind` / `Pack` / `PackService`，身份 `(kind, name)`、来源独立；`~/.harness/{agents,characters,skills}/<name>/<主文件>` 启动加载（一个包一个目录，主文件 `AGENT.md` / `CHARACTER.md` / `SKILL.md`），front matter（`name` / `description` / `applies`）可选；会话 system 带 character / skill catalog，`use_pack` 按 `(kind, name)` 激活并注入正文；agent kind 不进 catalog、`use_pack` 拒绝，只留给用户/配置选择 |
| 系统提示服务（`harness:prompt`：槽位 / 段 / agent 选择） | **已完成**：契约 `PromptSlot`（agent / rules / catalog / extra）+ `PromptSection` + `PromptService`；**宿主代码不含提示词文本**，agent 规则 / 表达风格 / 任务流程分别来自 `~/.harness/{agents,characters,skills}/`；`agent`/`catalog` 为保留名；拼接顺序、块分隔、标题渲染归宿主；`prompt.agent` → `HARNESS_AGENT` → 缺省 `default`；`HARNESS_LOG=debug` 落 system 全文 |
| 默认提示词种子（`FileManager::seed` + `harness-core/resources/prompts/`） | **已完成**：目录级一次性种子（目录不存在才建并写默认文件，目录在就什么都不做 —— 删文件即「不用默认」）；三份默认提示词按各自的编写规范写（agent 约束 / skill 流程 / character 风格），`include_str!` 编进二进制 |
| 启动代理（宿主内置 `tui`，插件可接替或新增） | **已完成**：`Proxy`（能力）+ `ProxyService`（容器）；落表按 `Proxy::name()`、同名覆盖并记警告；代理表与 service 表独立 |
| 内置 TUI（两栏布局：对话记录 / 输入框 / 信息栏） | **已完成**：真实输入与光标、鼠标点击定位与滚轮滚动、粘贴（含中文）、中文按显示宽度折行、滚动与跟随、终端恢复双兜底；**对话已接线** —— Enter 进后台线程、流式增量落地、助手正文按 Markdown 渲染（代码块 / 列表 / 表格 / 引用 / 链接）、推理与工具各占独立块；**叠层** —— Ctrl+P 命令面板、运行时后端切换、模型参数（推理档位 / 输出上限）、写工具授权；右栏仅一行状态 |
| 命名空间身份（`NamespacedKey`） | **已完成**：service 用它做隔离（同名可并存）；proxy 不用它 —— 名字就是 `Proxy::name()` |
| 数据目录与文件系统（`~/.harness`、`HARNESS_HOME` 覆盖、声明即登记、首次生成不覆盖、原子写） | **已完成**：`FileManager` 在 `harness-api`，宿主条目全部经它取路径 |
| 自动化测试 | 按当前约定**不在源码里写测试模块**（`cargo test` 跑 0 个）：验证靠宿主实跑 + `clippy`。曾有的 347 个内嵌测试已全部移除（2026-11-04） |
| 插件运行时上下文 `PluginContext` | **已实现**：仅在 `on_load` 传入一次，由宏自动保存；插件用 `self.context()` 读取（`ContextSlot` 是宏的生成物，`on_load` 默认空实现） |
| 上下文（消息 / `History` / 会话容器） | **已落地**：消息类型与模板、`History`（多轮成立的关键）、`Session`（`SessionId` + 消息序列，暂只当容器用，不承担预算 / 压缩 / 持久化）；窗口预算、压缩、遗忘**未做** |
| 依赖图（`depends` / `soft_depends` 拓扑排序） | 未开始（数据已在 `PluginMeta` 里） |
| 插件清单文件（id / version / api_version / entry + 指纹） | 未开始 |
| 插件目录扫描与多插件编排 | 未开始 |
| 服务版本（同名接口的版本协商） | 未开始 |
| 模型层（能力契约 / 提供商 / 目录 三层） | **已完成**，见上文「模型层」章节。旧单 crate 探索代码（原 `harness-backup/`）已删除，仅存于 git 历史 |
| 沙箱：文件中间层 `harness:fs` | **已完成**：围栏（canonicalize + 词法 + dev/ino 身份兜底）、原子写、结构化 `Denied`、变更审计；`read-only` / `workspace-write` / `danger-full-access` 三模式 |
| 沙箱：程序执行 `harness:exec` | **已完成（Linux）**：bwrap → Landlock 后端链、真实探测、超时杀进程组、输出截断、无后端 fail-closed；Windows 仅 fail-closed 骨架 |
| 对话循环（turn / step 骨架、多步、工具、取消） | **已完成**：`Agent` 按步调模型，步内执行工具（先过 `ToolCallRequested` 门禁、`catch_unwind` 兜 panic），跨步累计用量；轮结束由"没有工具调用"判定。**没有固定步数上限**（对齐 dsh）：刹车是用户取消（`Esc`，步边界生效）与重复调用保护（同一工具 + 相同参数连续 5 次先提醒、10 次结束本轮） |
| 会话日志（append-only 事实源，与分发事件是两套东西） | **未开始** |
| embedding 后端（向量能力的真实实现） | **已完成**：`harness-local` 的 `bge` 提供商（BERT + `[CLS]` 池化 + L2 归一化，进程内），权重目录见「本地进程内模型」 |

> 以下按时间倒序记录的里程碑**按当时状态保留**：其中出现的 `ABI 7 → 8`、`8 → 9`、`ABI_VERSION` 仍为 9
> 都是当日事实；2026-11-16 起按上文「开发阶段固定 1」的约定，版本号已收敛为 `1`，不再随变更递增。

### 2026-11-15：流式 + 工具调用 + TUI Markdown

- **流式**：`LlmModel::stream` + `Delta`（ABI 7 → 8），`Chat` 走 SSE，工具调用按 `index` 分片归并；
- **工具**：`harness:tool` 契约与容器，内置 `read_file` / `write_file`（一律走 `harness:fs`）；
  循环在步内执行工具，`ToolCallRequested` 门禁 + `catch_unwind` + 32 步预算；
- **TUI**：对话接线、流式块、推理块、工具块，助手正文按 Markdown 排版
  （`pulldown-cmark` → ratatui `Span`，CJK 按显示宽度折行）；
- **验证**：`cargo check` / `clippy` 通过；`cargo test` 仍为 0 个用例；
- **已知限制**：工具策略取部署默认（会话级策略未接）、自动重试未做、判别 / 向量无真实后端。

### 2026-11-15：TUI 叠层（命令面板 / 后端切换 / 工具授权）

- **叠层框架**：`overlay.rs` 管状态与按键，`view.rs` 最后绘制（`Clear` + 居中矩形）；
  `App.overlays` 是栈，栈顶独占输入，`Esc` 关栈顶，`Ctrl+C` 全局退出并回绝挂起授权。
- **命令面板**：`Ctrl+P`，过滤 + `↑↓` + `Enter`；命令有切换后端、清空输入、回到底部、退出。
- **后端切换**：按 `ProviderService::kinds()` 列出，空参数装载；成功后 `Agent` 换模型
  （下一步生效）并登记回 `harness:llm`；失败原因进对话记录。
- **工具授权**：`write_file` 执行前弹窗（允许一次 / 总是允许 / 拒绝）；对话线程阻塞等决定，
  拒绝作为失败结果回到模型。策略集中在 `tool::requires_approval`，插件工具暂不放行。
- **验证**：`cargo check` / `clippy` 通过；tmux 下实跑命令面板、过滤、后端切换（切到
  `hello:plugin-llm` 并完成一轮对话）、授权允许 / 拒绝两条路径（临时改插件返回 `write_file`
  调用，验证后已还原）；`cargo test` 仍为 0 个用例。

### 2026-11-16：叠层蒙版

- 叠层绘制完后，把**栈顶弹窗矩形以外**的 cell 逐格压暗：前景色按 55%、背景色按 40% 缩放，
  终端默认色（`Color::Reset`）换成深灰底 / 中性灰前景；弹窗矩形跳过，保持原亮度。
- 标准 16 色先映射到 xterm 近似 RGB 再缩放，保留色相；`Indexed` 色直接落到蒙版兜底色。
- `NO_COLOR` 下颜色会被 crossterm 丢弃，改用 `Modifier::DIM`，至少保留层级感。
- 验证：`cargo check` / `clippy` 通过；tmux 捕获确认弹窗外出现 `48;2;16;16;19` 背景与
  `38;2;118;120;128` 前景，弹窗内仍是原色（`49` / `38;5;*`）。

### 2026-11-16：提供商容器对齐服务风格（ABI 8 → 9）

- **契约**：`ProviderRegistry` 更名 `ProviderService`，与 `ProxyService` / `ToolService` 同构；
  `register` 增加注册来源参数（覆盖日志能打出「谁覆盖了谁」），新增统一装载入口
  `load(kind, spec)`（默认方法，未知 `kind` 统一报 `LoadError::UnknownKind`）；
- **宿主**：内置提供商（六个预设 + `llama`）从容器构造时自播种改为 `main` 在容器入表后登记；
  `provider::service()` 门面统一从服务表取用，装配器与 TUI 走同一个实例、同一条 `load`；
- **不做**：不把每个 `Provider` 拆成独立服务条目 —— 服务表「接口类型即 key」，
  按 `kind` 动态注册要么给每个 provider 造静态接口类型，要么给服务表加按名注册的旁路；
  容器才是正确形状。能力类型（生成 / 判别 / 向量）由 `ModelRef` 变体表达，
  新增能力 = 加变体 + `ABI_VERSION` +1；
- **验证**：`cargo build` / `clippy` / `fmt --check` 通过；`cargo test` 仍为 0 个用例；
  `HARNESS_HOME` 指向临时目录实跑：七个内置提供商登记、示例插件以 ABI 9 加载、
  插件提供商 `hello:plugin-llm` 登记成功并被配置装配到。

### 2026-11-16：包（character / skill）与系统提示

- **契约**：新增服务 `harness:pack`（`PackKind` / `Pack` / `PackService`）——
  `character`（表达风格）、`skill`（任务流程）、`agent`（规则，保留给用户/配置）共用一套容器；
  身份是 `(kind, name)`，`source` 独立，不把类型塞进名字。
- **加载**：`~/.harness/{agents,characters,skills}/*.md`，front matter（`summary` / `applies`）可选；
  非法包名、空正文、未闭合 front matter 一律拒绝并告警，启动日志列出包目录摘要。
- **提示**：会话开始组装 system（agent 规则 + character / skill catalog），
  `Agent::new` 从空历史改为带系统提示；agent 包不进入 catalog，模型看不到也激活不了。
- **工具**：内置 `use_pack(kind, name)`，`kind` 枚举只有 character / skill；正文作为工具结果
  进入上下文（append-only、可审计、缓存友好）。
- **agent 选择**：`HARNESS_AGENT=<name>` 从 `agents/<name>.md` 取 agent 包拼到 system 开头；
  未设置时用 `default`；显式选择找不到时告警并回退 `default`。
- **验证**：`cargo build` / `clippy` / `fmt --check` 通过；临时 `HARNESS_HOME` 实跑 ——
  两个包加载、catalog 2 个、工具清单含 `use_pack`；另测了非法包名 / 空正文 / 未闭合 front matter
  被拒且日志可读。
- **已知限制**：包正文只能靠「同 kind 后激活覆盖」切换，没有显式卸载；未做按路径自动触发；
  agent 选择只有环境变量入口（配置字段 / TUI 选择器未做）；没有 token 预算裁剪；
  `ABI_VERSION` 仍为 9（新增契约，不改现有布局）。

### 2026-11-16：系统提示服务化（`harness:prompt`）

- **起因**：提示是八个默认件里唯一不能扩展的宿主能力 —— 规则是 `prompt.rs` 里的 `const`，
  agent 选择只有环境变量，插件一行都加不进去；同时 `prompt::system()` 自己查服务表，
  与 `Agent` 的 model / events / tools 显式注入不一致。
- **契约**：新增 `harness_api::prompt` —— `PromptSlot`（agent / rules / catalog / extra，
  声明顺序即渲染顺序）+ `PromptSection`（slot / name / source / title / body，全 `&'static`）
  + `PromptService`（`register` / `list` / `agent` / `set_agent`）。
- **宿主**：`prompt.rs` 拆成 `prompt/{mod,container,builtin}` —— 渲染器按槽位拼块、
  块间空一行、标题渲染成 `## 标题`；容器是 `harness:prompt`，与 tool / pack 同构
  （非保留名同名替换并打来源），`agent` 选择是容器里唯一的运行期状态。
- **保留名**：`agent` / `rules` / `catalog` 由 `RESERVED` 声明，插件注册同名段被拒并告警；
  宿主纪律段**不登记进容器**，由渲染器直接放在 rules 槽最前 —— 纪律没有「被替换」的路径。
- **入口**：`config.json` 新增 `prompt` 段（`prompt.agent`），配置优先、`HARNESS_AGENT` 兜底，
  启动时解析一次写进容器；包名规则挪到 `pack::valid_name`，文件加载与配置校验共用一份。
- **可观测**：`HARNESS_LOG=debug` 会落 system 全文（调提示词的主要手段）；`info` 只留一行摘要。
- **示例插件**：在 `on_enable` 里追加 `hello:note` 段（`extra` 槽），验证扩展点端到端可用。
- **配置兼容**：`prompt` 是可选段，旧 `config.json` 不写也能用，`FORMAT_VERSION` 不变。
- **验证**：`cargo build` / `clippy` / `fmt --check` 通过；`cargo test` 仍为 0 个用例；
  临时 `HARNESS_HOME` 实跑 —— 配置选中 agent 包、插件段进入提示、catalog 列出 character / skill、
  保留名探针被拒（`false` + 警告）、`HARNESS_AGENT` 兜底生效、非法包名在启动报配置错误。
- **已知限制**：只在会话开始时组装（中途新登记的包不进 catalog）；没有 token 预算裁剪；
  段顺序与槽位集合不开放给配置；TUI 仍不能看 / 选 agent。

### 2026-11-16：提示词全部移到数据目录（默认种子）

- **起因**：宿主代码里还留着一份 agent 纪律文本（`prompt/builtin.rs` 的 `RULES`），
  与 `agents/` 目录里的规则混在一起 —— 用户改不到它，也分不清「哪句是代码、哪句是我的文件」。
- **做法**：删掉代码里的提示词文本，agent 规则 / 表达风格 / 任务流程分别只来自
  `~/.harness/{agents,characters,skills}/`；`render()` 不再往 rules 槽写任何内容。
- **种子**：新增 `FileManager::seed`（**目录级**判断）+ `FileSpec::seeded`（`const` 版本的带内容声明）；
  首次运行创建目录并写入 `harness-core/resources/prompts/` 里的默认提示词，目录已存在则什么都不做 ——
  删掉默认文件就是「我不用默认提示词」，不会被写回来。
- **选择**：`prompt.agent` → `HARNESS_AGENT` → 缺省 `default`；显式选择找不到时告警并回退 `default`，
  `default` 也不存在则静默不用 agent 规则（用户三个目录清空 = 不要系统提示）。
- **保留名收敛**：`RESERVED` 从 `agent`/`rules`/`catalog` 收到 `agent`/`catalog`（宿主只渲染这两块）。
- **规范**：新增「提示词编写规范」（三类文体各自的骨架、长度、常见错误），参考
  [OpenCode 的 skills 约定](https://opencode.ai/docs/en/skills/)与 DSH 的分段式系统提示。
- **验证**：`cargo build` / `clippy` / `fmt --check` 通过；临时 `HARNESS_HOME` 实跑五组 ——
  首次运行建三目录并写入种子、改过的内容重启不被覆盖、删文件保留目录不重新生成（agent 段消失）、
  删整个目录重新生成、显式 `prompt.agent` 生效、指向不存在的包告警并回退 `default`。

### 2026-11-16：`page_render` 离屏渲染工具

- **起因**：高优先级 TODO「截图 / 渲染工具」—— 填「视觉效果验证」的缺口（最刚需）。
- **形状**：对齐 dsh 的 `office_render`：工具只做参数校验、输入读取与结果整理，
  `harness:exec` 起 `--headless=new` 的 chromium 渲染，`harness:fs` 写产物；
  不新增服务、不动 `ABI_VERSION`。
- **静默**：全程无窗口、不抢焦点；`HOME` / `XDG_*` / `TMPDIR` 指向临时目录，渲染进程不碰用户浏览器数据。
- **视口与证据**：`viewports`（最多 6 个）、`scale`（1..=3）、`reduced_motion`
  （`--force-prefers-reduced-motion`）、`at_ms`（注入脚本暂停动画并统一 `currentTime`，SMIL 走
  `pauseAnimations`）；注入在**字节层**完成，不破坏非 UTF-8 页面。
- **产物**：`<workspace>/renders/<源主名>/<宽>x<高>[-s<scale>][-rm][-t<at_ms>].png`；
  默认 `open: true`，经 `harness:exec` 用系统默认程序打开，打开失败只告警。
- **上限**：6 视口 / 8 MiB 像素 / 8192 边长 / 32 MiB 字节，超限报错不截断；只读沙箱直接拒绝。
- **已知限制**：只截视口不做整页（要 `captureBeyondViewport`，属后续 CDP 方案）；
  结果只有文本路径，模型看不到像素（多模态契约另立一条）。
- **验证**：`cargo build` / `clippy` / `fmt --check` 通过；本地临时冒烟（验证后已删除）实跑
  定格 1200 ms、reduced-motion、scale 2、SVG（CSS + SMIL）、默认程序打开六组，
  产物尺寸与画面符合预期，临时目录与源目录副本均无残留。

### 2026-11-16：`run_command` 命令执行工具

- **起因**：高优先级 TODO「命令执行工具」—— 填「跑校验脚本」的缺口。
- **形状**：对齐 dsh 的 `bash`：`ExecRequest` 薄封装，一律走 `harness:exec`；
  非零退出 / 超时 / 信号只是结果标记，基础设施失败才报错。
- **参数**：`program` + `args`（不绑 shell）、`cwd`、`env`（追加 / 覆盖）、`stdin`（≤ 64 KiB）、
  `timeout_ms`（只可能被配置收紧）。
- **环境**：宿主只提供 `PATH` / locale，`HOME` / `TMPDIR` 指临时区，不泄漏宿主凭据变量。
- **审批**：`tool::requires_approval` 扩到 `write_file` / `run_command`。
- **已知限制**：执行是批式的，没有后台任务、没有流式输出；输出只保留前缀（执行器边读边截断），
  不是 dsh 的截尾 + spill 文件。
- **验证**：`build` / `clippy` / `fmt --check` 通过；本地临时冒烟（验证后已删除）实跑
  stdout/stderr/非零退出、env、stdin、cwd、超时、缺命令、只读文件系统拒绝写入八组，
  输出与标记符合预期。

### 2026-11-16：多模态（图片进请求）

- **起因**：`page_render` 落盘后模型看不到像素，"截图 → 效果验证"的闭环断在模型这一头。
- **契约**：`Message.images: Vec<ImagePart>`（`Arc<[u8]>` 让快照克隆不复制字节）、
  `ToolOutcome::Ok { text, images }`、`ToolContext.accepts_images`、`LlmModel::accepts_images()`。
- **编码**：纯文本消息仍发字符串；带图消息发内容数组 + `image_url` `data:` URL（base64 自带实现，
  零新增依赖）；工具结果的图片因协议限制改为"整批工具结果之后补一条 user 消息"；路线不收图时
  丢弃图片并写 `[image omitted: ...]` 占位。
- **工具**：`page_render` 结果随图（4 张 / 8 MiB / 16 MiB 上限）；新增 `read_image`
  （扩展名 + 文件头校验、8 MiB 上限、PNG 报宽高、不支持视觉时明确报错）。
- **配置**：`params.images: true` 声明该路线收图（不改配置结构、不升 `FORMAT_VERSION`）。
- **验证**：`build` / `clippy` / `fmt --check` 通过；本地临时冒烟（验证后已删除）验证
  base64 与 Python 输出一致、带图/不带图的请求体形状、工具结果拆成 tool + user、
  `page_render` 与 `read_image` 的图片字节与 label、文本模型拒绝读图、伪造 PNG 被拒。
- **已知限制**：没有图片解码 / 缩放 / 转码（不做像素级压缩）；没有附件库与持久化；
  TUI 不渲染图片；真实"视觉模型看图"需要配置一条声明 `params.images` 的路线。

### 2026-11-16：`deepseek-flash` 默认收图

- **问题**：`read_image` 报"当前模型不支持图片输入" —— 不是 DeepSeek 没有视觉能力，
  而是收图能力此前只认 `params.images`，环境变量回退路径还把 `supports_images` 写死成 `false`。
- **依据**：官方文档 `deepseek-flash` 支持 OpenAI 兼容 Chat Completions 的图片输入
  （内容块数组 + data URL），`deepseek-v4-pro` 不收；旧名 `deepseek-v4-flash-vision-exp` 由 Flash 承接。
- **做法**：`deepseek::supports_images(model)` 按模型名给默认规则；`Preset` 增加 `images_for` 钩子，
  `params.images` 从 `bool` 改为 `Option<bool>` 以支持显式关掉；环境回退路径用 `HARNESS_IMAGES=1/0`
  覆盖，且不再写死 `false`。
- **验证**：`build` / `clippy` / `fmt` 通过；本地临时冒烟（验证后已删除）验证
  `deepseek` 默认收图、`deepseek-v4-pro` 不收、显式 `images` 可开可关、其它预设默认不收、
  环境回退默认收图且 `HARNESS_IMAGES=0` 可关闭。
- **剩余**：真正的看图还得配一条视觉路线；DeepSeek 的 Anthropic 兼容 Messages API
  （`/anthropic`，图片 block 形状不同）尚未接入，当前走 OpenAI 兼容 `/chat/completions`。

### 2026-11-16：去掉固定步数预算

- **起因**：一轮最多 32 步是自己加的上限，多次工具往返就会撞上"步数预算耗尽"；
  dsh 的 turn 循环没有步数上限，靠用户中止、`repeat-tool-reminder` 与超时收住。
- **做法**：删掉 `MAX_STEPS`；新增 `Agent::cancel_turn()`（TUI 在回合进行中按 `Esc` 触发），
  在**步边界**检查并收尾（`TurnEndReason::Aborted`），保证上下文里不出现没有结果的工具调用；
  新增 `RepeatGuard`：同一工具 + 相同参数（JSON 规范化后比较）连续 5 次插入一条提醒、
  连续 10 次以 `Blocked` 结束本轮。
- **验证**：`build` / `clippy` / `fmt` 通过；本地临时冒烟（验证后已删除）用脚本模型验证
  40 个不同工具步不再被截断、相同调用第 10 次触发停止并给出原因、`cancel_turn` 在步边界
  结束为 `Aborted`。
- **已知限制**：取消只在步边界生效，正在进行的模型请求（最长 120s）与工具调用不会被中断；
  真正打断网络请求需要 transport 层支持，另起。

### 2026-11-16：会话容器落到上下文层

- **起因**：`Session` 原名指界面运行器（`proxy/tui/session.rs`），而 `harness-core/src/context/`
  里还有个空壳 `Session`，两处共用同一个名字；更根本的是**上下文没有身份** ——
  "这段对话写到哪、谁在跑"无法表达，多任务与多界面都无从挂靠。
- **做法**：删掉 `harness-core/src/context/`（从未接线的空壳）；在 `harness-api/src/context/`
  新增 `session.rs`：`SessionId`（进程内单调递增）+ `Session`（身份 + `History`）。
  `Agent` 改为持有 `Arc<Session>`（`with_history` → `with_session`），执行器不再拥有上下文。
- **范围**：这一步只把会话**当容器**用 —— 不做窗口预算、压缩、遗忘、持久化，也不做服务容器；
  界面运行器暂时仍叫 `Session`，改名与接线等下一步安排。
- **验证**：`build` / `clippy` / `fmt` 通过；本地临时冒烟（验证后已删除）确认两个 `Session`
  身份不同、消息互不串台、`Display` 形如 `session-N`。

### 2026-11-18：本地进程内模型（`harness-local`）

- **起因**：判别（laya）与向量（bge）只有降级件，生成只能经 llama-server 或远端 HTTP；
  三条能力都需要一个"在本进程里直接跑权重"的实现，不起外部服务、不占端口。
- **形状**：新增 crate `harness-local`，只依赖 `harness-api` 契约与 candle / tokenizers；
  三类能力各一个静态 `Provider`（`bge` / `laya` / `qwen3-local`），由宿主在 `register_builtins`
  里登记，装配路径与远端预设完全相同（`kind` + `dir` + `params`）。契约零改动：
  `Embedding` / `DecisionModel` / `LlmModel` 三个 trait 原样实现。
- **异步加载**：`Provider::load` 只校验目录并返回空壳，权重在 `prewarm` 的后台线程里读
  （`Slot`：Pending → Loading → Ready / Failed）；未就绪时 `embed` / `decide` 返回 `None`、
  生成返回错误 —— 启动不会被 600 MB 级权重卡住。
- **后端**：`bge` = BERT + `[CLS]` 池化 + L2 归一化；`laya` = ModernBERT 主干 + 决策头
  （题型 / 选项 / state 拼装，softmax 出概率，熵归一化成置信度）；`qwen3-local` = GGUF Q8_0
  量化 + ChatML + 本地采样（重复惩罚 → 温度 → top-k → top-p，自带 xorshift 采样器，不引 rand）。
- **验证**：`build` / `clippy`（0 警告）/ `fmt --check` 通过；真实权重实跑三类调用 ——
  bge 相似度区分正确、laya 单选与评分题判别正确、qwen3 生成与用量统计正确；
  宿主启动日志显示三个提供商已登记，装配链按配置接替了在位降级件。
- **已知限制**：只走 `Device::Cpu`；`qwen3-local` 不渲染工具清单（0.6B 无 function calling），
  但 `Message` 里真出现工具调用字段时仍报 `Fatal::Unsupported`；超上下文直接报错、不静默截断；
  candle 给 workspace 加了约 70 个包，首次编译变慢。

### 2026-11-18：滚轮固定 3 行

- **起因**：滚轮一次只滚一行，回看长对话要搓很多下。
- **做法**：`Action::ScrollUp` / `ScrollDown` 从"一行"变成"一个刻度"，一次 3 行
  （`proxy/tui/app.rs` 的 `WHEEL_LINES`）；叠层里的滚轮仍是逐项选择。
- **不做系统设置**：Windows 有「每次滚动的行数」（`WheelScrollLines`），Linux / macOS 没有等价项；
  只在一家读会让同一份界面的手感分成两套，所以三平台统一 3 行。
- **验证**：`build` / `clippy`（0 警告）/ `fmt --check` 通过；pty 里启动 TUI 送滚轮事件不崩、
  `Ctrl+C` 正常退出。

### 2026-11-18：推理档位与输出上限可配

- **起因**：此前只有一个 `thinking: bool`（默认关），而 DeepSeek 服务端默认是**开思考、effort=high**；
  关着思考画图 / 写长文件，模型没有"先算构图再落笔"的空间。
- **形状**：`ChatOptions.thinking: bool` → `reasoning: Reasoning`（`off` / `low` / `high` / `max`，缺省 `high`）
  + `max_tokens: Option<u32>`；`params.reasoning`（也认 `true` / `false`）与 `params.maxTokens` 落到配置上。
- **映射**：DeepSeek 方言发 `thinking.type` + `reasoning_effort`（`off` 时只发前者）；
  llama.cpp 只有开关，`chat_template_kwargs.enable_thinking` 取 `reasoning.enabled()`。
  `max_tokens` 不出现时由服务端按模型与档位自己决定。
- **环境回退**：`HARNESS_REASONING` / `HARNESS_MAX_TOKENS`（原 `HARNESS_THINKING` 移除）。
- **验证**：`build` / `clippy` / `fmt` 通过；本地假服务实收请求体三种形态 ——
  缺省 `{"thinking":{"type":"enabled"},"reasoning_effort":"high"}`、
  `max` + `maxTokens` 时多出 `"max_tokens":4096` 与 `"reasoning_effort":"max"`、
  `off` 时只剩 `{"thinking":{"type":"disabled"}}`；配置解析实跑覆盖 `off/low/HIGH/max/minimal/ultra/true/false`
  与非法值（`banana` 报错）。

### 2026-11-18：包改成目录格式（对齐 opencode skill 规范）

- **起因**：包只能是一个扁平 `.md`，写不下「一份技能 + 它的清单/脚本/模板」；字段叫 `summary`，
  与外部的 skill 规范（opencode / dsh：目录 + `SKILL.md` + `name` / `description`）对不上。
- **格式**：一个包 = 一个目录，目录名即包名，正文在同名主文件里（`AGENT.md` / `CHARACTER.md` /
  `SKILL.md`，大小写不敏感）。front matter 全部可选：`name`（缺省取目录名）、`description`
  （catalog 里的选择依据，旧名 `summary` 仍认）、`applies`。
- **目录里其它文件**：激活结果带上包目录，模型用 `read_file` 按需读 —— 技能包可以带清单、脚本、模板。
- **不再兼容**：扁平 `<name>.md` 在启动时告警并跳过（迁移方式写进「包」章节）。
- **契约**：`Pack.summary` → `Pack.description`，新增 `Pack.dir`、`PackKind::main_file()`；
  与 ABI 同批重建处理。
- **种子**：默认提示词挪到 `resources/prompts/{agents,characters,skills}/default/<主文件>`，
  种子路径与磁盘布局一致。
- **验证**：`build` / `clippy` / `fmt --check` 通过；临时 `HARNESS_HOME` 实跑只见目录格式的包被加载
  （`skill/rust-review — Rust 代码审查清单`），扁平 `old-style.md` 与「目录里没有主文件」各告警一次，
  catalog 4 行；`use_pack` 的结果带上了包目录（见下条验证）。

### 2026-11-18：TUI 模型参数面板

- **起因**：推理档位与输出上限配在 `config.json` / 环境变量里，改一次要退出重开；而调这两项正是
  "边聊边试"的场景。
- **形状**：`Ctrl+P` → 模型参数 → `↑↓` 选行、`←→`（或 `Tab` / `Shift+Tab`）循环改值，改一次就调一次
  `LlmModel::configure`，下一次请求即生效；面板打开时从模型取快照，宿主把成功的结果写回 `App`。
- **能力自述**：契约层 `LlmModel` 追加 `options() -> Option<ModelOptions>` / `configure(ModelOptions) -> bool`
  （都带默认实现）。只有远端 `chat` 后端返回 `Some`（参数放在进程内的 `Mutex` 里），本地权重与降级件
  返回 `None`，面板据此决定给不给入口。`ModelOptions` = 推理档位 + 输出上限。
- **ABI**：这两个方法占 vtable 槽位，`ABI_VERSION` 固定期间仍按"宿主与全部插件同批重建"处理。
- **验证**：`build` / `clippy`（0 警告）/ `fmt --check` 通过；pty 实跑：打开面板 → `→` 两次再 `←` 一次
  （档位按 high → max → off → max 循环）→ `Esc` → 提交一轮，假服务收到的请求体里 `reasoning_effort`
  为 `max`；另一轮 `↓` 到「输出上限」改一档，请求体 `max_tokens` 为 2048；没有密钥（降级件）时选同一条
  命令得到「当前生成后端不支持运行时改参数」的旁注。

### 2026-11-18：`edit_file` 局部替换工具

- **起因**：只有 `write_file`（整体覆盖），改一笔要重吐整个文件 —— 既费 token，也容易把别处改坏，
  于是模型倾向"一次画完不再动"。
- **形状**：`edit_file`（对齐 dsh 的 `edit`）：`path` + `old_string` + `new_string` + `replace_all`；
  命中必须唯一，多处命中报出次数并拒绝，空 `old_string` / `old == new` 直接拒绝；
  替换规则收在 `builtin/splice.rs`（纯文本、不碰文件系统），工具只负责读写与结果信封。
- **结果**：回 `<path>` + 替换处数 + 替换后那一行（截断 200 字符），不回显整个文件。
- **审批**：`tool::requires_approval` 扩到 `write_file` / `edit_file` / `run_command`。
- **验证**：`build` / `clippy` / `fmt` 通过；`splice` 单独实跑覆盖唯一命中 / 多处拒绝 /
  `replace_all` / 未命中 / 空 old / old==new / 多行 / 删成空串八种输入，结果与预期一致。

### 2026-11-20：图片请求预算（旧图 offload）

- **起因**：图片挂在历史上常驻，而每次请求都会把整段历史里的图片重新编码进请求体
  （`image_url` + `data:` URL）。没有上限时长会话迟早超过服务端 / 网关的请求体上限，
  之后每一次请求都失败，会话只能新开。
- **做法**：新增 `chat::images`（`ImageBudget` + `project`），`Chat` 在编码前投影一次：
  保留图片超预算时**最老优先**移除，并在该消息正文末尾追加一行稳定占位
  （label / mime / 大小 / `read_image` 重读提示）。投影只影响本次请求，**不改历史**。
- **预算**：张数与字节双上限（字节按 base64 实发长度算）；默认 50 张 / 20 MiB，
  配置 `params.maxImages` / `params.maxImageBytes`，写 `0` 表示不带图；移除量按量子
  向上取整（默认 10 张 / 1 MiB），避免每加一张图就重写请求前缀。
- **验证**：`check` / `clippy` / `fmt --check` 通过；本地临时用例（验证后已删除）覆盖
  预算内原样借用、张数溢出按量子移除最老、字节溢出移除、单消息多图按顺序保留；
  不写内嵌测试（沿用「`cargo test` 跑 0 个」的约定）。
- **已知限制**：图片缩放 / 转码（像素级压 token）未做 —— 那是编码之外的另一层，
  需要引入解码库；dsh 的 `Files API`（`file_id` 引用，免去请求体携带字节）属 Anthropic
  兼容 Messages 协议，落点是同日接入的 `deepseek-messages` 后端（图片尚未接）。

### 2026-11-20：Messages 协议族骨架（`deepseek-messages`）

- **起因**：OpenAI 兼容族不是唯一形状；DeepSeek 的 Anthropic 兼容 `/anthropic` 一直"记录在案但没接"，
  而它才是图片 `file_id` 引用（Files API）的落点 —— dsh 用的就是这条。
- **做法**：新增 `chat::messages` 独立基座（不与 `Dialect` 混用）：请求编码（`system` 顶层、
  `text` / `tool_use` / `tool_result` block）、响应解码（`text` / `thinking` / `tool_use`）、
  SSE 解析（`message_start` → `content_block_*` → `message_delta` → `message_stop`）、
  `x-api-key` + `anthropic-version` 鉴权；`stream.rs` 抽出通用 `read_sse`，两族共用分帧。
- **装配**：`provider::messages::MessagesProvider`（`kind = "deepseek-messages"`，默认端点
  `https://api.deepseek.com/anthropic`，密钥 `DEEPSEEK_API_KEY` / `HARNESS_API_KEY`），
  由 `register_builtins` 登记；`params` 与 OpenAI 兼容预设同形。
- **验证**：`check` / `clippy` / `fmt --check` 通过；本地临时用例（验证后已删除）覆盖地址规整、
  请求形状（`system` 顶层 + `tool_use` / `tool_result`）、带图明确拒绝、响应解码（正文 +
  `tool_use` + 用量）、错误信封、SSE 累加（正文 + 工具参数分片）与错误事件；宿主实跑日志列出
  `deepseek-messages`，配置装配出 `deepseek-messages:deepseek-flash`。
- **已知限制**：图片（base64 / `file_id`）与 Files API 未接入（下一阶段）；thinking 签名回放未做
  （因此不发 `thinking`、`reasoning_content` 不回放、推理档位不生效）；扩展 block
  （`tool_addition` / `tool_removal`）未接入；真实端点需要密钥才能实跑。

### 2026-11-20：Messages 图片（base64 / `file_id`）与 Files API

- **起因**：Messages 后端接入后图片仍是"未接入"；而 `file_id` 引用正是 dsh 的"专业图片接口"——
  请求体不带图片字节，只带一个 id。
- **做法**：`Messages` 支持两种 `source`：默认 `{type:"base64"}`（受请求级图片预算约束），
  `params.files: true` 时先上传再写 `{type:"file", file_id}`，并追加
  `anthropic-beta: files-api-2025-04-14`。
- **Files 客户端**（`chat/files.rs`）：`POST {root}/v1/files`（multipart：`expires_after[anchor]`、
  `expires_after[seconds]`、`file`）→ `{id}`；进程内缓存按 `(media_type, 内容)` 去重，
  文件存活 7 天、到期前 1 小时重新上传；上传失败**直接报错**（不回退 base64，避免静默降级）。
  `encode`（纯编码、无网络）永远走 base64，只有 `complete` / `stream` 会先上传。
- **配套**：`chat::files` 走新增的 `Transport::post_bytes`（任意字节 POST）；`params.images`
  缺省 `true`（关掉时按 OpenAI 族同一降级写 `[image omitted: ...]`）；`maxImages` /
  `maxImageBytes` 与 OpenAI 族共用同一份预算投影。
- **验证**：`check` / `clippy` / `fmt --check` 通过；本地临时用例（验证后已删除）覆盖
  user 图片 base64 block、tool_result 内嵌图片、`file_id` 切换 source、纯文本路线占位降级、
  预算 offload（12 张 → 保留 2 张）、multipart 形状、Files 地址规整；
  宿主实跑：`params.files: true` 的配置装配出 `deepseek-messages:deepseek-flash`。
- **已知限制**：真实上传与 `file_id` 引用需要密钥实跑（本机没有）；配额回收、过期清理、
  stale-id 重试未做（dsh 的 P3d 部分）；图片缩放 / 转码（降视觉 token）仍未做。

## 命名区分

- `anon_harness/`（本模块）：独立 Rust 模块。
- `personai/agent/harness.py`：主模块内的任务规格与控制子系统，与 Rust 模块无关。
- `docs/agent-harness-architecture.md`：主模块 Agent 任务体系的架构说明，同样与 Rust 模块无关。

## 验证

```bash
cargo test --manifest-path anon_harness/Cargo.toml            # 当前跑 0 个（不写内嵌测试）
cargo clippy --manifest-path anon_harness/Cargo.toml --all-targets
cargo fmt --manifest-path anon_harness/Cargo.toml --all -- --check

# 契约版本变化后先构建整个 workspace —— `cargo run -p harness-core`
# **不会重建示例插件**（它不是 harness-core 的依赖），否则你跑的是上次的插件产物
cargo build --manifest-path anon_harness/Cargo.toml

cargo run --manifest-path anon_harness/Cargo.toml -p harness-core   # 直接进全屏 TUI，Ctrl+C 退出
cargo run --manifest-path anon_harness/Cargo.toml -p harness-core -- __none__   # 只跑启动链路，不进 TUI

# 接口参考（rustdoc，零依赖生成）
cargo doc --manifest-path anon_harness/Cargo.toml --no-deps --open
```

实测输出（2026-11-15，默认构建，`cargo build` 后跑 `-- __none__` 只走启动链路）：

```text
[07:13:39] [INFO ] [host] 数据目录：/home/example/.harness
[07:13:39] [INFO ] [host] 配置：/home/example/.harness/config.json
[07:13:39] [INFO ] [host] 沙箱：文件围栏 workspace-write（工作区 /home/example/.harness/workspace）
[07:13:39] [INFO ] [host] 内置启动代理：tui
[07:13:39] [INFO ] [host] 内置工具：read_file、write_file
[07:13:39] [INFO ] [host] 已加载插件：hello
[07:13:39] [INFO ] [plugin] on_load：上下文已就绪
[07:13:39] [INFO ] [plugin] on_enable：greeter 已就绪，试调用 → Some("你好，世界")
[07:13:39] [INFO ] [plugin] on_enable：事件监听器已挂载（turn/start）
[07:13:39] [INFO ] [plugin] on_enable：示例判别模型已登记到 harness:decision，接替 Some("未接入（判别）")
[07:13:39] [INFO ] [plugin] on_enable：插件提供商 hello:plugin-llm 已登记（新增），宿主可按配置调用它装载
[07:13:39] [INFO ] [plugin] on_enable：启动代理 hello:ui 已登记
[07:13:39] [INFO ] [host] 模型装配：配置无条目，全部走默认件
[07:13:39] [ERROR] [host] 没有名为 __none__ 的启动代理
```

日志行格式是 `[UTC 时间] [级别] [target] 正文`，`target` 就是产生日志的模块
（`host` / `plugin` / `service` / `provider` / `sandbox` / `tui` / `tool`）。

把配置换成插件的提供商（`HARNESS_HOME` 指向临时目录，`config.json` 里写
`llm: { kind: "hello:plugin-llm", params: { greeting: "…" } }`）——
**宿主按配置调用插件注册的提供商装载，装出来的模型接替了默认件**：

```text
[12:00:00] [INFO ] [plugin] on_enable：插件提供商 hello:plugin-llm 已登记（新增），宿主可按配置调用它装载
[12:00:00] [INFO ] [host] 模型装配：llm（hello:plugin-llm）→ hello:plugin-llm，接替了已在位的 未接入（生成）
```

宿主没有裸 `println!`：所有输出都走 `core/logging`（`log` 门面 + 自己的 sink）。
启动阶段控制台与 `~/.harness/logs/harness.log` 同时收到；进全屏 TUI 前关掉控制台去处，
退出或失败时再恢复 —— 所以画面不会被日志冲花，错误也不会只留在文件里。

鼠标与粘贴在 pty 下实跑过：点击输入框把光标放到点击处，随后输入或粘贴都按编辑器光标插入；
滚轮上滚解除跟随，`Ctrl+End` 回到底部并恢复跟随。`Enter` 提交后进入后台对话线程，
流式增量按块落地，界面不会因为模型慢而卡住。

指定未注册的启动方式时（`cargo run -p harness-core -- web`）：

```text
[12:00:00] [ERROR] [host] 没有名为 web 的启动代理
```

插件注册同名启动方式时（`Proxy::name()` 返回 `tui`，来源 `hello`）：

```text
[12:00:00] [INFO ] [proxy] 覆盖注册：tui（hello 覆盖了 harness）
```

随后 `proxy::service()?.get("tui")` 取到的是**插件的实现**，而不是内置的 `Tui`。

容错也已验证：把文本文件冒充 `.so` 后，宿主记录
`[WARN ] [host] 插件跳过（路径）：打开动态库失败：dlopen failed` 并正常退出（退出码 0），不 panic。

调研依据：[Rust harness 库生态调研](harness-library-survey.md)（选型结论：编排层自研）、
工作空间 `.workspace/deepseek-rust-research.md`（DeepSeek API 实测记录）、
`dylib-plugin-demo/README.md`（原生动态库插件的硬约束清单）。
