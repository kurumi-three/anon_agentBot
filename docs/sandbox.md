# 沙箱系统

> 状态：**P0–P2 已实施，P3 骨架，P4 待接入**（2026-11-03 定稿并落地）。
> 适用范围：`anon_harness` 模块的**文件操作能力**与**程序执行能力**。
> 前置阅读：[harness 模块](/harness)（契约层 / 宿主 / 服务表）、[服务接口参考](/service-api)。
> 参考实现：DeepSeek Harness 的 `fs-sandbox` 与 `sandbox-local` —— **只借鉴思路，不照搬代码**。

## 1. 结论速览

| 议题 | 定稿 |
| --- | --- |
| 分层 | **文件操作**走宿主中间层（服务 `harness:fs`）；**程序执行**是宿主内置默认件（服务 `harness:exec`），插件可接替 |
| 文件围栏 | 进程内策略检查（可信代码检查模型控制的路径），**不是内核边界** |
| 执行隔离 | 宿主内置执行器自动调用系统安全代理（Linux bwrap / Landlock；Windows 受限令牌 + Job Object），**是内核边界** |
| 围栏范围 | 只围栏**变更**（写、删、改名、建目录）；**读不围栏**（默认），保留 `readDeny` 可选 |
| 模式 | `read-only` / `workspace-write`（默认）/ `danger-full-access` |
| 策略 | **逐调用携带** `SandboxPolicy`；fs 与 exec 消费同一份，避免两边约束到不同根 |
| 无后端 | **fail-closed**：`ExecStatus::Unavailable`，绝不静默无隔离执行 |
| 强制执行 | 如实报告 `Enforcement::Full / Partial`，不把部分能力说成完整 |
| ABI | 新增模块与服务**不动** `PluginVTable` / `PluginContext` / `ABI_VERSION`（当前 1，开发阶段固定） |
| 首版平台 | Linux 已落地（bwrap → Landlock）；Windows 首版为 fail-closed 骨架（受限令牌 + Job Object 待落地） |
| 扩展点 | 非主流 OS / 容器 / 远程执行器：插件注册同名 `harness:exec` 接替，不动 ABI |

### 1.1 实施状态（2026-11-03）

| 阶段 | 状态 | 落在哪 |
| --- | --- | --- |
| **P0** 文件中间层 | **已实施** | `harness-api/src/sandbox/fs.rs`、`harness-core/src/sandbox/fs/`；`main.rs` 注册 `harness:fs` |
| **P1** 执行能力（bwrap） | **已实施** | `harness-api/src/sandbox/exec.rs`、`harness-core/src/sandbox/exec/`；`main.rs` 初始化后注册 `harness:exec` |
| **P2** Landlock | **已实施** | `harness-core/src/sandbox/exec/landlock.rs`；本机实测 ABI 10，`Enforcement::Full` |
| **P3** Windows 骨架 | **部分**：fail-closed 骨架 | `harness-core/src/sandbox/exec/windows.rs` 明确返回"尚未落地"，`exec` 走 `Unavailable`；`cargo check --target x86_64-pc-windows-gnu` 通过 |
| **P4** 工具接入 | **未开始** | 阻塞于对话循环 / 工具层尚未实现 |

验证结果（本机，2026-11-03）：

- `cargo test`：**355 通过 / 0 失败 / 3 忽略**（api 69、core 275 + 2 忽略、示例插件 7、doctest 4 + 1 忽略；2026-11-04 配置分层重构后复测）；
- `cargo clippy --all-targets`：零告警；`cargo fmt --check`：无差异；
- 启动链路实测：`bwrap（Full）：bubblewrap 0.13.1；read-only 探测通过`；强制 `landlock` 时 `landlock（Full）：Landlock ABI 10`；强制 `windows-acl` 时 `none（Partial）` 并给出原因；
- 隔离实测：bwrap / Landlock 各自验证了"工作区内可写、区外写入失败且无残留文件"，超时命令被杀且进程组被回收。

## 2. 背景与定位

`anon_harness` 当前是**原生动态库插件宿主**：宿主维护服务表与启动代理表，并提供文件 / 执行两个默认件；业务能力由插件以服务形式提供（见 [harness 模块](/harness)）。agent 循环与工具执行尚未实现，所以沙箱现在落地的定位是：

> **工具执行层的底座**：先把"文件怎么读写、命令怎么执行"这两条唯一的出入口定下来，后续 agent 工具（read / write / edit / bash）只经这两个出入口，不再直接碰 `std::fs` / `std::process`。

为什么是两条能力线，而不是一个"大沙箱"：

- **文件操作**是纯逻辑（路径判定 + 本地 I/O），所有工具、所有插件都要用，放宿主内置最稳，不把基础能力押在某个插件能否加载上；
- **程序执行**依赖平台机制与外部程序（`bwrap`、`landlock` syscall、Windows 安全 API），失败必须 fail-closed。主流平台（Windows / macOS / Linux）是宿主**开箱即用**的必需能力，做成插件会让"没有隔离"变成可接受的默认状态；所以默认件内置，服务身份保留给非主流 OS / 容器 / 远程执行器接替。

这不是 DSH 的独有设计：它同样把**策略围栏**（进程内，防误写）与**内核隔离**（外部 runner，防不可信代码）分开。区别只在实现载体（DSH 是 TS 插件 + Cordis 注入，我们是 Rust 服务表 + 宿主默认件，插件可接替）。

## 3. 设计决策记录

| # | 决策 | 理由 |
| --- | --- | --- |
| 1 | 文件操作统一走中间层，不直接暴露 `std::fs` | 只有一个出入口才能审计、才能统一围栏、才能后续换实现（虚拟 FS / 远程 FS） |
| 2 | 程序执行由**宿主内置**默认件，插件可接替 | 主流 OS 必须开箱即用；把隔离做成可选插件会让"没有沙箱"成为可接受的默认状态。后端代码集中在 `core/sandbox/exec`，插件仍可注册同名服务接替（非主流 OS / 容器 / 远程） |
| 3 | 两个出入口都注册为服务：`harness:fs`、`harness:exec` | 与 `harness:event` / `harness:model` / `harness:provider` 同构；插件可调用、可接替；新增服务不动 ABI |
| 4 | fs 方法集**只含基础读写与变更**，不含 `edit` / `patch` | `edit` 可由 `read + write` 组合；过早扩大跨 dylib trait 方法集会让后续改 ABI 更贵 |
| 5 | exec 契约是 `SandboxRunner::exec`（实现方自己 spawn） | 实现方要负责选后端、构造包装命令、超时回收、输出截断；只返回 argv 无法表达 `pre_exec` 装 Landlock。宿主内置实现与插件接替共用这份契约 |
| 6 | 默认模式 `workspace-write` | 工具可正常生成文件（工作区 + 临时区），写出界被拒；与 DSH 默认一致 |
| 7 | Linux 后端链 bwrap → Landlock | 有 bwrap 用 namespace 级隔离（最强）；没有则用 Landlock（内核 5.13+，无需 root）；都没有则 fail-closed |
| 8 | Linux 先行，Windows 出骨架 | Windows 没有等价 Landlock，ACL 授权链更长；先保证 Linux 可用，Windows 明确标 `Partial` 并用交叉 `cargo check` 兜住 |

## 4. 术语

| 术语 | 含义 |
| --- | --- |
| **围栏（fence）** | 可信代码里对模型控制路径做的策略检查；变更是"检查后委托"，不是内核强制 |
| **containment** | 判断目标路径规范化后是否等于某个根或位于其下 |
| **可写根（writable roots）** | `workspace-write` 允许写入的目录集合：工作区根 + 显式额外根 + 平台临时区 |
| **enforcement** | 后端实际管控的完整性：`Full`（承诺的全部文件效果）或 `Partial`（只管控子集） |
| **fail-closed** | 没有可用隔离后端时拒绝执行，而不是无隔离透传 |
| **系统安全代理** | 提供内核级隔离的外部机制/程序：bwrap、Landlock、Windows 受限令牌 + Job Object |
| **denial 方言** | 不同后端拒绝文件操作时产生的错误文本/错误码差异（后续用于把"被沙箱拒绝"与"命令自身失败"分开） |
| **升级（escalation）** | 经用户批准后，某一次调用用更宽的模式重试；首版不做，后续用事件门禁实现 |

## 5. 分层架构

```text
调用方（未来的文件工具 / bash 工具 / 其他插件）
   │  fs  : sandbox::fs::FileSystem（文件操作唯一出入口）
   │  exec: sandbox::exec::SandboxRunner（程序执行唯一出入口）
   ▼
┌─────────────────────────────────────────────────────────────────────┐
│ harness-api/src/sandbox/                                             │
│   mod.rs      SandboxMode / SandboxPolicy / Enforcement /            │
│               writable_roots（唯一真源）                              │
│   fs.rs       FileSystem + FsEntry / FsMetadata / FsError            │
│   exec.rs     ExecRequest / ExecOutcome / SandboxError /             │
│               RunnerCapability / SandboxRunner                       │
└─────────────────────────────────────────────────────────────────────┘
      ▲ impl sandbox::fs::FileSystem          ▲ impl sandbox::exec::SandboxRunner
┌─────┴──────────────────────────────┐   ┌───┴──────────────────────────────┐
│ harness-core/src/sandbox/          │   │ harness-core/src/sandbox/exec/   │
│   policy.rs       策略解析          │   │   mod.rs      初始化 / 注册      │
│   containment.rs  包含判定          │   │   probe.rs    后端探测           │
│   audit.rs        审计              │   │   bwrap.rs    Linux namespace    │
│   fs/                              │   │   landlock.rs Linux LSM          │
│     mod.rs        FsHub             │   │   windows.rs  Windows 骨架      │
│     local.rs      原子写            │   │   process.rs  超时/截断/回收     │
│   服务 harness:fs                  │   │   settings.rs 执行限额           │
│                                    │   │   服务 harness:exec              │
└────────────────────────────────────┘   └──────────────────────────────────┘
        插件（cdylib）：业务服务；也可注册同名服务接替 fs / exec
                     （非主流 OS / 容器 / 远程执行器）
```

`fs` 和 `exec` 都放在 `sandbox/` 下，理由不是"名字里都有沙箱"，而是它们是**同一个沙箱子系统的两条能力线**：

- **`sandbox/fs` 不是通用文件库**：它是**唯一受策略约束的文件出入口** —— 变更受围栏、写入原子化、变更记审计；读取默认放行；
- **`sandbox/exec` 是唯一受内核隔离的程序出入口**：bwrap / Landlock / 受限令牌；
- 两者消费同一份 `SandboxPolicy`，可写根由同一个 `writable_roots` 派生，所以不会约束到不同的根。

职责边界：

- **api**：只放"能对调用方承诺什么"——类型、trait、错误、能力。不读配置、不碰平台细节、不做 I/O。
- **core 的 fs 中间层**：策略解析 → 围栏 → 本地 I/O → 审计。它是 `FileSystem` 的唯一实现，也是所有文件操作的唯一入口。
- **core 的 exec 内置件**：只做"把一次执行交给系统安全代理"，并把结果如实带回。它不定义文件策略，只消费调用方传入的 `SandboxPolicy`；主流平台默认件，插件可接替。
- **插件**：扩展点。可以加业务服务，也可以注册同名身份接替 `harness:fs` / `harness:exec`（非主流 OS、容器、远程执行器走这条）。
- **策略解析**：宿主 `sandbox::PolicyResolver` 是唯一来源；fs 中间层与 exec 内置件都从同一份 `SandboxPolicy` 派生可写集合。**可写根派生函数 `writable_roots` 放在 `harness-api`**：宿主内置实现与插件接替实现必须调用同一份代码，而插件依赖不到 bin crate。

## 6. 与 DSH 的对照

| DSH 的做法 | 本设计 | 说明 |
| --- | --- | --- |
| 两层沙箱：`fs-sandbox`（策略围栏）与 `sandbox-local`（进程隔离） | ✅ 采用 | 围栏是进程内检查，内核边界只由 executor 提供 |
| 三种模式 `read-only` / `workspace-write` / `danger-full-access` | ✅ 采用 | 词汇、配置、错误信息保持一致，便于后续对齐 |
| 只围栏变更，读取不围栏 | ✅ 采用 | 写/编辑/删除/移动受围栏；读全开（防误写与越界写，不防读泄漏） |
| 逐调用携带策略 | ✅ 采用 | `policy: Option<&SandboxPolicy>`，`None` 用部署默认；工具层必须显式传 |
| containment：canonicalize + 词法 + 文件身份兜底 | ✅ 采用 | Unix 用 `dev + ino`；Windows 首版只做词法 + canonicalize，标为已知限制 |
| 变更方法先 `checkedTarget` 再委托 | ✅ 采用 | 检查返回的目标就是实际写入的目标，不用"检查这里、写那里" |
| 无后端 fail-closed、`full/partial` 如实报告 | ✅ 采用 | 不做静默无隔离透传 |
| executor 后端链：Linux bwrap → Landlock；Windows ACL 受限令牌 | ✅ 采用（Windows ACL 后置） | 与 DSH 同思路；默认件由宿主内置，插件可接替（契约不变） |
| `confine(argv)` 返回包装后的 argv，由消费方 spawn | ❌ 不采用 | 我们让实现方自己 spawn（宿主内置执行器或插件）：Landlock 需要 `pre_exec`，无法用 argv 表达 |
| 结构化 `FS_SANDBOX_DENIED` + 模型可见标记 + 同轮升级提示 | 部分采用 | 首版给结构化 `FsError::Denied`；模型可见标记与升级提示留给工具层 |
| Cordis 注入 / `ctx.sandboxPolicy` 服务 / approval 流程 | ❌ 不照搬 | 策略由调用方显式传递；审批后续走 `harness:event` 门禁 |
| 按会话隔离的 Windows 临时目录 + SID | 后续 | 首版 Windows 不做 ACL 授权，只做受限令牌 + Job Object |

## 7. 公开接口

公开面按 **策略 / 执行 / 文件** 三块拆在 `sandbox` 子模块里，与宿主 `sandbox/` 的目录结构一一对应。

### 7.1 `harness-api/src/sandbox/mod.rs`：策略

```rust
pub enum SandboxMode {
    ReadOnly,
    WorkspaceWrite,
    DangerFullAccess,
}

pub struct SandboxPolicy {
    pub mode: SandboxMode,
    /// workspace-write 的写入边界；会话不可变 cwd 就在这里
    pub workspace_root: PathBuf,
    /// 显式额外可写根；read-only 下不生效
    pub additional_writable_roots: Vec<PathBuf>,
}

pub enum Enforcement {
    /// 后端管控了该模式承诺的全部文件效果
    Full,
    /// 只管控子集（旧内核 ABI / Windows ACL 边界），调用方自行决定是否接受
    Partial,
}

/// 可写根派生：fs 围栏与 exec 后端共用的唯一真源
pub fn writable_roots(policy: &SandboxPolicy) -> Vec<PathBuf>
```

### 7.2 `harness-api/src/sandbox/exec.rs`：执行契约

```rust
pub struct ExecRequest {
    pub program: PathBuf,
    pub args: Vec<String>,
    pub cwd: PathBuf,
    /// 全量环境，由调用方（工具层）决定，不继承宿主环境
    pub env: Vec<(String, String)>,
    pub stdin: Vec<u8>,
    pub timeout: Duration,
    /// stdout / stderr 各自上限
    pub output_limit: usize,
    /// 审计与日志用（如 "tool:bash"）
    pub label: Option<String>,
}

pub struct ExecOutcome {
    pub status: ExecStatus,
    pub stdout: Vec<u8>,
    pub stderr: Vec<u8>,
    pub truncated: bool,
    pub duration: Duration,
    /// 后端名由实现方定义，用 String 避免枚举成为 ABI 负担
    pub backend: String,
    pub enforcement: Enforcement,
}

pub enum ExecStatus {
    Exited(i32),
    Signaled(i32),
    TimedOut,
    /// 无可用安全代理：命令从未执行（fail-closed）
    Unavailable { reason: String },
}

pub enum SandboxError {
    /// 执行器未注册 / 宿主未就绪
    Unavailable { reason: String },
    /// 后端明确拒绝执行（例如策略要求网络隔离但后端只支持文件隔离）
    Refused { backend: String, reason: String },
    /// 已尝试执行但失败（spawn / 管道 / 回收）
    Failed { reason: String },
}

pub struct RunnerCapability {
    pub backend: String,
    pub enforcement: Enforcement,
    /// 例如 "bwrap 0.9；Landlock ABI 5"
    pub note: String,
}

pub trait SandboxRunner: Send + Sync {
    fn exec(&self, request: &ExecRequest, policy: &SandboxPolicy) -> Result<ExecOutcome, SandboxError>;
    fn capability(&self) -> RunnerCapability;
}

impl ServiceInterface for dyn SandboxRunner + 'static {
    const NAME: NamespacedKey = NamespacedKey::new("harness", "exec");
}
```

### 7.3 `harness-api/src/sandbox/fs.rs`：文件契约

```rust
pub trait FileSystem: Send + Sync {
    fn read_text(&self, path: &Path, policy: Option<&SandboxPolicy>) -> Result<String, FsError>;
    fn read_bytes(&self, path: &Path, policy: Option<&SandboxPolicy>) -> Result<Vec<u8>, FsError>;

    // 以下 6 个是变更，受围栏
    fn write_text(&self, path: &Path, content: &str, policy: Option<&SandboxPolicy>) -> Result<(), FsError>;
    fn write_bytes(&self, path: &Path, content: &[u8], policy: Option<&SandboxPolicy>) -> Result<(), FsError>;
    fn create_dir(&self, path: &Path, policy: Option<&SandboxPolicy>) -> Result<(), FsError>;
    fn remove_file(&self, path: &Path, policy: Option<&SandboxPolicy>) -> Result<(), FsError>;
    fn remove_dir(&self, path: &Path, policy: Option<&SandboxPolicy>) -> Result<(), FsError>;
    fn rename(&self, from: &Path, to: &Path, policy: Option<&SandboxPolicy>) -> Result<(), FsError>;

    // 观察类：不围栏
    fn stat(&self, path: &Path) -> Result<FsMetadata, FsError>;
    fn list(&self, path: &Path) -> Result<Vec<FsEntry>, FsError>;
}

impl ServiceInterface for dyn FileSystem + 'static {
    const NAME: NamespacedKey = NamespacedKey::new("harness", "fs");
}

pub enum FsError {
    /// 结构化拒绝：携带有效模式与目标路径，工具层据此渲染提示
    Denied { mode: SandboxMode, path: PathBuf, reason: String },
    NotFound { path: PathBuf },
    InvalidPath { path: PathBuf, reason: String },
    Io { path: PathBuf, reason: String },
}

pub struct FsMetadata {
    pub path: PathBuf,
    pub is_file: bool,
    pub is_dir: bool,
    pub is_symlink: bool,
    pub len: u64,
    pub modified: Option<SystemTime>,
}

pub struct FsEntry {
    pub name: String,
    pub path: PathBuf,
    pub is_dir: bool,
    pub len: u64,
}
```

两条使用纪律：

1. **工具层必须显式传 `policy`**；`None` 只用于宿主内部/无会话调用的回退，不用于模型驱动的操作。
2. **首版不做 `edit` / `patch`**：工具层用 `read + write` 组合；等真实需求稳定再加方法（加方法是破环变更，须同批重建宿主与全部插件；开发阶段 `ABI_VERSION` 固定为 1）。

### 7.4 跨 dylib 纪律

- `SandboxMode`、`Enforcement`、`ExecStatus`、`FsError` 都是**跨边界枚举**：变体只追加在末尾，追加属破环变更，须同批重建宿主与全部插件（开发阶段不递增 `ABI_VERSION`；判别式移位会静默错位，见 [harness 模块](/harness)）。
- `String` / `Vec` / `PathBuf` 跨边界依赖"同一工具链 + 同一分配器"的既有前提，与 `Answers`、`LoadError` 同一条约定。
- `FileSystem` / `SandboxRunner` 是跨 dylib 的 trait（vtable）：首版把方法集定完，之后新增方法须同批重建宿主与全部插件（开发阶段不递增 `ABI_VERSION`）。

## 8. 文件中间层（`harness-core/src/sandbox/fs/`）

### 8.1 调用链

```text
FileSystem 方法（如 write_text）
 1. checked_target(path, policy, kind)   ← 只对变更 6 个方法
      ├─ mode == DangerFullAccess      → 原样放行
      ├─ mode == ReadOnly              → FsError::Denied
      └─ mode == WorkspaceWrite        → resolve（最深存在祖先 canonicalize + 缺失后缀）
                                        → 必须落在某个 writable root 之下
                                        → 拒绝时返回 Denied
 2. 用 checked_target 返回的**新目标**做实际 I/O    ← 检查的就是写入的那个
 3. 审计（仅变更操作；成功与拒绝都记）
```

定位方式按操作语义分两种（`TargetKind`）：

| kind | 用于 | 末级符号链接 | 解析规则 |
| --- | --- | --- | --- |
| `Resolved` | 写入、建目录、改名**目标端** | 跟随（与 shell 的 `>` 一致） | `resolve_target`：最深存在祖先 canonicalize + 缺失后缀 |
| `Entry` | 删除、改名**源端** | 不跟随 | `resolve_entry`：父目录 canonicalize + 末级名字原样拼回 |

为什么删除必须用 `Entry`：`remove_file(工作区/link)` 的语义是"删掉这个目录项"。
若先按 `Resolved` 解析成链接指向的真实文件，删掉的就是目标文件、链接留成悬空 ——
一次不可见的错误删除；链接指向区外时则会永远删不掉链接本身。
删除指向目录的符号链接同理：要在 `rmdir` 之前识别出它不是目录，改用 `unlink`。

读取（`read_text` / `read_bytes`）与观察（`stat` / `list`）直接委托本地 I/O，不做围栏；`readDeny` 非空时先做一次显式拒绝检查（首版默认空）。

### 8.2 可写根：单一来源

```rust
// 实现在 harness-api/src/sandbox/mod.rs：宿主内置执行器与插件接替实现都要用
// 同一份规则，而插件依赖不到 bin crate，所以放在契约层。
/// 与 exec 内置件共享同一份可写集合：fs 围栏与 shell 后端绝不会约束到不同根
pub fn writable_roots(policy: &SandboxPolicy) -> Vec<PathBuf> {
    match policy.mode {
        // 只有固定接收器（如 /dev/null），没有可写目录
        SandboxMode::ReadOnly => Vec::new(),
        SandboxMode::WorkspaceWrite => {
            let mut roots = vec![policy.workspace_root.clone()];
            roots.extend(policy.additional_writable_roots.iter().cloned());
            roots.push(std::env::temp_dir());
            roots
        }
        // 不围栏，不消费这份集合
        SandboxMode::DangerFullAccess => Vec::new(),
    }
}
```

这条函数是**唯一真源**：文件围栏用它，exec 内置执行器构造 bwrap profile / Landlock 授权时也按同一规则派生。两处必须同步，文档与单测都钉住"同源"。

### 8.3 containment

```rust
/// 解析目标：最深存在祖先 canonicalize，缺失后缀原样拼回
fn resolve_target(path: &Path) -> io::Result<PathBuf>;

/// 解析目录项：父目录 canonicalize，末级名字原样拼回（删除与改名源端用）
fn resolve_entry(path: &Path) -> io::Result<PathBuf>;

/// 目标是否等于 root 或在其之下
/// 1) 词法快速路径（大小写按平台）
/// 2) 词法不等时沿祖先链比对文件身份（Unix: dev + ino），识别符号链接/别名
fn is_under(target: &Path, root: &Path) -> io::Result<bool>;
```

- Unix：`std::os::unix::fs::MetadataExt` 的 `dev` / `ino` 做身份兜底；
- Windows：首版只做 canonicalize + 大小写不敏感词法比较；8.3 别名与文件身份兜底**标为已知限制**，不静默假装已做到；
- `resolve_entry` 要求父目录可解析（删除/改名不凭词法猜），根目录、`..`、`.` 这类没有末级目录项的路径直接拒绝。

### 8.4 原子写

`write_text` / `write_bytes`：同目录临时文件 + 改名。

- Unix：`std::fs::rename` 原子覆盖；
- Windows：`std::fs::rename` 目标存在会失败，首版先删后改名（**非原子**，文档标注），后续用 `ReplaceFileW`。

临时文件名需带进程/随机后缀，权限跟随目标文件（Unix 上先 `umask` 再 `chmod`，避免临时文件比目标更宽松）。

### 8.5 策略解析（宿主 `sandbox::PolicyResolver`）

```rust
pub struct PolicyResolver { /* 来自 config.json 的 sandbox 段 */ }

impl PolicyResolver {
    /// 会话不可变 cwd → 策略（workspace_root = cwd）
    pub fn for_session(&self, cwd: &Path) -> SandboxPolicy;

    /// 审批后的更宽/更窄重试：返回新策略，不改任何全局状态
    pub fn with_mode(&self, base: &SandboxPolicy, mode: SandboxMode) -> SandboxPolicy;
}
```

- 工具层解析**一次**，把同一个 `SandboxPolicy` 同时传给 fs 与 exec；
- `additional_writable_roots` 每次调用前校验：必须存在、必须是目录、不能是符号链接，否则 `FsError::InvalidPath`；
- 首版没有跨会话共享状态，所以并发的两个会话可以用不同策略互不影响。

**读拒绝名单（`readDeny`）的判定语义**：

| 情形 | 行为 |
| --- | --- |
| 条目指向**尚不存在**的路径（保护将来出现的文件） | 配置期按 `resolve_target` 规范化后接受，运行期做词法命中判定 |
| 目标在条目之下（词法命中） | `FsError::Denied` |
| 条目存在且与目标有别名关系（符号链接 / 绑定挂载） | 文件身份兜底命中 → `Denied` |
| 条目**无法解析**（缺失层级里出现 `..`、空路径等） | 配置期 `PolicyError`，宿主不启动；运行期（直接构造配置）`FsError::InvalidPath` |

fail-open 是被明确禁止的方向：名单写错时拒绝读，而不是放行。

### 8.6 审计

`~/.harness/sandbox/fs.jsonl`，只记变更（成功与拒绝都记），每行一条 JSON：

```json
{"ts":1791309461,"mode":"workspace-write","op":"write","path":"/home/u/.harness/workspace/a.txt","result":"ok","durationMs":1}
{"ts":1791309462,"mode":"read-only","op":"remove","path":"/etc/passwd","result":"denied","reason":"不在任何可写根之下"}
```

- 默认不记读；`audit.reads = true` 时才记；
- 只记摘要，不记文件内容（避免把密钥写进日志）；
- 目录按需创建（遵守"有文件才建子目录"的既有约定）。

### 8.7 服务注册与宿主启动

`main.rs` 在注册 `harness:event` / `harness:model` / `harness:provider` 之后注册 `harness:fs` 与 `harness:exec`（后者先探测后端），并把当前沙箱事实写进日志：

```text
[12:00:00] [INFO ] [host] 沙箱：文件围栏 workspace-write（工作区 /home/u/.harness/workspace）
[12:00:00] [INFO ] [host] 沙箱审计：/home/u/.harness/sandbox/fs.jsonl（开启）
[12:00:00] [INFO ] [host] 沙箱后端：bwrap（Full）：bubblewrap 0.13.1；read-only 探测通过
[12:00:00] [INFO ] [host] 已注册服务：["harness:event", "harness:exec", "harness:fs", "harness:model", "harness:provider", "hello:greeter"]
```

`FsHub` 作为 `static` 实例注册（与其他默认件一致），内部无全局可变状态；策略从配置构造一次。

## 9. 程序执行能力（宿主内置，`harness:exec`）

### 9.1 结构

```text
harness-core/src/sandbox/exec/
  mod.rs        初始化：读限额 → 探测后端 → 注册 harness:exec；退出时回收子进程
  runner.rs     SandboxRunner 实现：选后端 → 包装命令 → 执行 → 结果
  bwrap.rs      Linux：bwrap argv profile + spawn
  landlock.rs   Linux：父进程构造 ruleset，pre_exec 只做 syscall
  windows.rs    Windows：受限令牌 + Job Object（首版 fail-closed 骨架）
  process.rs    spawn / stdin / 输出截断 / 超时杀进程组 / 回收
  probe.rs      后端探测（一次，缓存到进程结束）
  settings.rs   从 sandbox.exec 派生执行限额（只能收紧，不能放大）
```

执行能力是**宿主默认件**，不是插件：不用 `cdylib`，不依赖 `export_plugin!`，
也不在启动时扫描插件目录。主流平台开箱即用；插件要换后端（非主流 OS / 容器 / 远程）
时注册同名服务 `harness:exec` 接替（9.7）。

### 9.2 后端链与探测

```text
Linux   : bwrap（存在且功能探测通过） → Landlock（内核 ABI 可用）
Windows : 受限令牌 + Job Object（ACL 授权后续）
其它    : 无候选 → ExecStatus::Unavailable（命令绝不无隔离运行）
```

- 每个候选真实执行一次 `read-only` profile 包 `true`，退出 0 才认为可用；
- 结果在**进程生命周期内**缓存（`exec::init` 探测一次）；
- 探测失败不 panic：返回结构化原因，宿主照常启动，能力行写清楚"没有可用的安全代理"。

### 9.3 bwrap profile（read-only）

```text
bwrap
  --ro-bind / /
  --dev /dev
  --proc /proc
  --unshare-pid          # 私有 PID：命令可管后代，但看不到宿主进程
  --die-with-parent      # 宿主退出即回收
  --new-session          # 防 TIOCSTI
  --clearenv             # 清空 bwrap 继承到的环境
  --setenv PATH /usr/bin:/bin   # 调用方环境逐项重放
  --setenv FOO bar
  -- /usr/bin/echo hi
```

**launcher 环境与沙箱内环境是两件事**：bwrap 自身是隔离建立之前运行的动态链接程序，
调用方环境里的 `LD_PRELOAD` / `LD_AUDIT` / `GLIBC_TUNABLES` 之类会在**宿主权限**下生效，
等于把沙箱外的代码执行权交给调用方。所以：

- bwrap 进程自身用最小环境启动（只留 `PATH` / `LC_ALL`）；
- 调用方给的全量 `ExecRequest.env` 一律经 `--clearenv` + `--setenv` 交给沙箱内的命令 ——
  沙箱里的进程看到的环境"不多不少"就是调用方那一份。

`workspace-write` 追加：

```text
  --bind <workspace_root> <workspace_root>
  --bind <additional_root> <additional_root>
  --bind <temp_dir> <temp_dir>          # 临时区本身就在 writable_roots 里
```

- `read-only` 只给固定接收器（`/dev/null` 等）可写；
- 可写根来自与 fs 中间层相同的 `writable_roots` 派生规则；
- 实现在"是否追加 `--tmpfs /tmp`"上做了取舍：临时区已经是可写根之一，
  用 `--bind` 才能让 fs 与 exec 看到**同一份**目录（8.2 的"同源"要求），
  所以不额外挂 tmpfs；
- profile 的拒绝方言（EROFS/EACCES 文本）首版只记录在 `capability().note`，不做自动分类。

### 9.4 Landlock（无 bwrap 时）

- 父进程：`landlock_create_ruleset` → `landlock_add_rule`（读按"读全开"授权 `/`，写按 `writable_roots` 授权，执行按策略）→ 得到 ruleset fd；
  - `landlock_add_rule` 的第 4 个参数是 **flags（u32）**，不是结构体大小（传错会得到 `EINVAL`）；
  - `allowed_access` 必须是被 `handled_access_fs` 覆盖的子集；规则按 ABI 逐级补齐（`REFER` ≥2、`TRUNCATE` ≥3、`IOCTL_DEV` ≥5）；
- `/dev` 单独授权 `WRITE_FILE`（`/dev/null` 等固定接收器），读仍由 `/` 的规则覆盖；
- 子进程 `pre_exec` **只做两个 syscall**：`prctl(PR_SET_NO_NEW_PRIVS, 1)` + `landlock_restrict_self(ruleset, 0)`；
- fork 之后不分配、不加锁、不格式化字符串（多线程进程里 `pre_exec` 的硬约束）；
- 旧内核 ABI 缺失的权限类别 → `Enforcement::Partial`，不夸大。

### 9.5 Windows（首版骨架）

- 目标实现：`CreateRestrictedToken`（deny-only SID / Low 完整性）+ `CreateProcessW`；
- Job Object：活动进程数、进程内存、CPU 时间上限，`KILL_ON_JOB_CLOSE` 保证整组回收；
- **首版只落 fail-closed 骨架**：`windows.rs` 返回结构化原因，`exec` 走 `Unavailable`，
  命令绝不无隔离执行；受限令牌、Job Object 与 ACL 写入授权都后置；
- 交叉 `cargo check --target x86_64-pc-windows-gnu` 已通过；`msvc` 需要本机 MSVC 工具链
  （Linux 上不会编译 Windows 分支）。

### 9.6 输出、超时与回收（核心内）

- stdout / stderr 各起一个读线程，边读边按 `output_limit` 截断；超限后继续读并丢弃，避免子进程写阻塞；
- 超时 → 杀进程组：Linux `setsid` + `kill(-pgid)`；Windows `TerminateJobObject`（骨架阶段退化为进程级 kill）；
- 等待回收，不留孤儿；宿主退出时 `exec::shutdown()` 关停仍在运行的子进程；
- **收尾有上限**：逃出进程组的孙进程（例如命令自己 `setsid`）会一直持有管道写端，读线程若在
  `join` 上死等，`exec` 就永不返回、`timeout` 形同虚设。实现上读端置为非阻塞（Unix），
  父进程最多等 `CAPTURE_GRACE`（200ms）就置停止位、交回已收内容 —— **一次 `exec` 的返回时间
  由自己的 timeout 决定，不由孤儿进程决定**。stdin 写线程同理不 `join`。

### 9.7 服务注册与接替

`main.rs` 在注册 `harness:fs` 之后初始化执行能力：

1. 从 `config.sandbox.exec` 构造执行限额（`ExecutionSettings`）；
2. `exec::init` 探测后端（一次，结果缓存）；
3. 以 `Priority::Normal` 注册 `harness:exec`。

接替规则与其它服务一致：插件注册同名身份、优先级 **>=** 当前条目即接替。于是：

- 主流平台**不依赖插件**：插件加载失败，文件围栏与执行隔离仍然可用；
- 插件接替是**扩展点**：非主流 OS、容器、远程执行器实现同一个 `SandboxRunner` 即可；
- 宿主退出时回收内置执行器的子进程；插件执行器自己负责自己的回收。

### 9.8 配置读取

执行能力在宿主内，直接读 `AppConfig::sandbox.exec`，不存在"宿主与插件各读一份、可能不一致"的问题。
插件若接替 `harness:exec`，按同一套约定自己读 `~/.harness/config.json`：
`HARNESS_HOME` → `HOME` / `USERPROFILE` 下的 `.harness`，只解释 `sandbox.exec` 子段。

## 10. 配置

`~/.harness/config.json` 增加 `sandbox` 段（与 `models` 平级；旧配置没有这一段也能读）：

```json
{
  "sandbox": {
    "mode": "workspace-write",
    "workspace": "workspace",
    "additionalWritableRoots": [],
    "readDeny": [],
    "audit": true,
    "exec": {
      "backend": "auto",
      "timeoutMs": 30000,
      "outputKb": 256
    }
  }
}
```

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `mode` | `workspace-write` | `read-only` / `workspace-write` / `danger-full-access` |
| `workspace` | 数据目录下的 `workspace/` | `workspace-write` 的写入边界；模板里写相对路径 `workspace`，相对数据目录解析（`HARNESS_HOME` 也能正确生效） |
| `additionalWritableRoots` | `[]` | 显式额外可写根；必须是存在的目录、不能是符号链接 |
| `readDeny` | `[]` | 可选读拒绝名单；首版默认空（读全开） |
| `audit` | `true` | 是否写 `~/.harness/sandbox/fs.jsonl`（宿主启动时打开；只记变更，不记内容） |
| `exec.backend` | `auto` | `auto` / `bwrap` / `landlock` / `windows-acl`；`auto` 走后端链 |
| `exec.timeoutMs` | `30000` | 默认执行超时（调用方可调小，不能调大过上限） |
| `exec.outputKb` | `256` | stdout/stderr 各自上限 |

路径规则：`~` 展开到 `HOME` / `USERPROFILE`（与 `paths.rs` 同一套来源）；相对路径相对数据目录解析。

## 11. 安全边界与威胁模型

| 层 | 是不是内核边界 | 防什么 | 挡不住什么 |
| --- | --- | --- | --- |
| `harness:fs` 文件围栏 | **不是**，是可信代码里的策略检查 | 模型控制路径造成的误写、越界写、误删 | 恶意进程/任意代码（它不经过这个接口） |
| `harness:exec` 内置执行器 | **是**（bwrap namespace / Landlock / ACL 令牌） | 不可信命令的越界写、进程窥探 | 内核漏洞、错误配置、后端能力缺失（用 `Partial` 标注） |

对应地：

- fs 围栏接受残余 TOCTOU（检查与系统调用之间祖先符号链接被替换）：写前重新 canonicalize 缩小窗口，与 DSH 同一威胁模型——它防的是"模型给的路径"，不是"对抗性宿主进程"；
- exec 必须 fail-closed：没有可用安全代理时返回 `Unavailable`，**绝不**静默透传原始命令；
- 两处都如实报告 `Enforcement::Full/Partial`，界面/工具层可以据此拒绝或提示；
- 读取不围栏是明确的威胁模型选择：读泄漏由 `readDeny`、审批门禁与工具层提示处理，不在首版扩大范围。

### 11.1 已知不对称：执行层绕开文件围栏

`harness:fs` 与 `harness:exec` 是两条独立的能力线，共享策略但**不共享读边界**：

- `readDeny` 只覆盖 `FileSystem::read_text` / `read_bytes`（`stat` / `list` 的契约里没有 policy 槽位）；
- `harness:exec` 里的命令走的是系统调用，不经过文件围栏 —— 它读什么完全由后端决定：
  bwrap 目前是 `--ro-bind / /`（宿主整个文件系统只读可见）且**未加 `--unshare-net`**；
  Landlock 是读全开（授权 `/`）且不隔离 PID / 网络。

后果：在 P4（工具接入）落地时，如果先接上 bash 而没补网络隔离，"读泄漏由 `readDeny` 兜底"
这句话就不成立（`cat ~/.ssh/id_rsa` 可读、网络可外发，都不经过围栏）。落地顺序因此固定为：

1. bwrap 加 `--unshare-net`（配置开关 `exec.network` 显式放开）+ `--cap-drop ALL`；
2. `capability().note` 里如实写清"网络、PID、读边界"的实际能力（bwrap 与 Landlock 不同）；
3. 再接入工具层。

## 12. 与现有架构的对接

| 事项 | 结论 |
| --- | --- |
| 服务 | 新增 `harness:fs` 与 `harness:exec`，**都由宿主提供默认件**；服务表机制不变，插件注册同名身份（优先级 >= 当前条目）即可接替（非主流 OS / 容器 / 远程） |
| ABI | 新增模块与 trait **不动** `PluginVTable` / `PluginContext` / `ABI_VERSION`；后续给 trait 加方法或枚举追加变体属破环变更（开发阶段固定 1，改为同批重建） |
| 事件 | 首版不发事件；后续在 fs 变更/exec 前发可取消事件做审批（`harness:event` 已有） |
| 配置 | 复用 `config.json` 的 `sandbox` 段（`config/sandbox.rs` + `config/exec.rs`）；模板由 `Default` 生成，自动带上 |
| 数据目录 | 审计 `~/.harness/sandbox/*.jsonl`；默认工作区 `~/.harness/workspace/`；不读 `.personai/` |
| 插件 | **不新增插件 crate**；`main.rs` 仍按固定列表加载示例插件并逐插件容错。执行后端内置在 `harness-core/src/sandbox/exec/`，插件只在需要换后端时接替 `harness:exec` |
| 工具层 | 后续 read/write/edit/bash 工具只经 `harness:fs` 与 `harness:exec`，不直接碰 `std::fs` / `std::process` |
| 文档 | 实现后同步 [harness 模块](/harness) 的目录树/进度表、`README.md`、工作空间 `info.md` / `index.md` |

## 13. 实施阶段与验收

| 阶段 | 内容 | 验收 |
| --- | --- | --- |
| **P0**（文件中间层） | api `fs` + `sandbox` 策略类型；core `FsHub`（围栏/containment/原子写/审计）；配置；注册 `harness:fs`；单测 | workspace 内写成功；写 `~/.ssh` → `Denied` 且文件不变；`rename` 双端校验；`read-only` 全拒；审计落盘；`cargo test` + clippy 全过 |
| **P1**（执行能力骨架） | api `SandboxRunner`；core `exec` 模块（probe + bwrap + process）；`main.rs` 初始化并注册 `harness:exec`；能力打印 | `echo` 在 read-only 下可执行；写工作区成功；写可写根之外被拒；睡眠超时被杀且无残留 |
| **P2**（Linux 无 bwrap 路径） | Landlock 后端（父进程 ruleset + `pre_exec` restrict）；`Partial` 标注 | 无 bwrap 时自动落 Landlock；旧内核缺权限类别 → `Partial`；两后端行为一致 |
| **P3**（Windows 骨架） | 受限令牌 + Job Object；交叉 `cargo check --target x86_64-pc-windows-msvc` | Windows 上命令可跑、超时整组回收、内存上限生效；`Partial` |
| **P4**（接入） | 工具层 read/write/edit/bash 改走 fs/exec；拒绝标记；事件审批 | 工具只能经沙箱操作文件与命令，工具层不再出现裸 `std::fs` / `std::process` |

> 实施进度（2026-11-03）：P0 / P1 / P2 已完成；P3 只落 fail-closed 骨架；P4 未开始。

验证命令（每个阶段都跑）：

```bash
cargo test  --manifest-path anon_harness/Cargo.toml
cargo clippy --manifest-path anon_harness/Cargo.toml --all-targets
cargo fmt --manifest-path anon_harness/Cargo.toml --all -- --check
cargo run --manifest-path anon_harness/Cargo.toml -p harness-core -- __none__
```

## 14. 风险与已知限制

1. **`FileSystem` / `SandboxRunner` 是跨 dylib trait**：方法集首版定完再发布；之后加 `edit/patch` 等方法须同批重建宿主与全部插件（开发阶段 `ABI_VERSION` 固定 1，不递增）。
2. **Landlock 的 `pre_exec` 安全**：已按"父进程构造 ruleset、子进程只做两个 syscall"实现；改 `landlock.rs` 时仍须守住这条，任何分配/加锁/格式化字符串都不允许进 `pre_exec`。
3. **bwrap 依赖**：用户机器没装 bwrap 就落 Landlock；两者都没有时 fail-closed，工具层要有清楚的提示。
4. **Windows 首版是 fail-closed 骨架**：受限令牌与 Job Object 尚未落地，`exec` 返回 `Unavailable`；交叉 `cargo check` 只证明 `cfg(windows)` 分支能编译，**不代表隔离成立**。
5. **策略漂移**：fs 围栏与 exec profile 必须从同一 `writable_roots` 派生；文档与单测钉住"同源"。
6. **读取不围栏**：明确的威胁模型选择（读泄漏由后续审批/黑名单处理），不在首版扩大范围。
7. **`bwrap` profile 细节易错**：`--ro-bind / /` 之后必须追加可写 bind；`/proc` 需要 `--unshare-pid`；漏 `--die-with-parent` 会留孤儿。
8. **Windows 原子写**：首版先删后改名，非原子；后续用 `ReplaceFileW`。另注：`std::fs::rename` 在 Windows 上是替换语义，`AlreadyExists` 分支实际不可达，当前实现没有"删成功、改名失败"的回滚。
9. **临时区默认可写**：`workspace-write` 的可写根包含 `std::env::temp_dir()`，因此 `/tmp` 下的任意路径都能通过文件围栏（与 DSH 默认一致）。写测试时"区外"不能放在 `/tmp`，否则测不出围栏 —— 本仓库的测试夹具因此放在 `target/` 下。
10. **`temp_dir()` 受环境变量控制**：`TMPDIR` / `TEMP` 被改到别处（例如家目录）时，`workspace-write` 的可写面跟着扩大。部署侧应确保宿主进程的临时目录是平台默认值。
11. **`workspace_root` 自身可被删除/改名**：围栏判定把"根自身"算作在根内，所以 `remove_dir(工作区根)`（空目录）与把整个工作区 `rename` 到临时区都能通过；会话后续写入会全部 `InvalidPath`。要禁止需在围栏里显式拒绝 `target == root`。
12. **`stat` / `list` 不受 `readDeny` 约束**：契约签名里没有 policy 参数（trait 方法即 vtable 槽位），readDeny 保护目录的**文件名、大小、mtime** 仍可被枚举；内容读取仍会被拒。
13. **相对路径锚在宿主进程 cwd**：`resolve_target` / `resolve_entry` 对相对路径用 `current_dir()`，不是会话 `workspace_root`。工具层应始终传绝对路径。
14. **真机用例会静默假绿**：`bwrap` / `landlock` 不可用时测试用 `return` 跳过（不是 `#[ignore]`），`cargo test` 全绿但不代表隔离被验证过。需要真机门禁时应加 `HARNESS_REQUIRE_BWRAP` / `HARNESS_REQUIRE_LANDLOCK` 之类的 gate。
15. **Landlock 的 `Full` 判定**：当前 `ABI ≥ 3` 即报 `Full`，但 `IOCTL_DEV` 要 ABI ≥ 5 才纳入 handled 集合 —— ABI 3/4 的内核上 ioctl 类操作不受控（含终端 `TIOCSTI` 类注入），与"不夸大"纪律不符，应改判 `ABI ≥ 5`。
16. **非 Linux 的进程回收**：`kill_group` 在非 Linux 上是空实现、`terminate` 退化为杀单进程；`danger-full-access` 在这些平台确实会 spawn，超时可能留孤儿（Windows 后端落地 Job Object 后解决）。
17. **执行侧没有审计**：`ExecRequest.label` 目前全链路未使用，exec 模块不写 `sandbox/` 审计（fs 有）；接入工具层前应补上（只记 argv 摘要与结果，不记 env 内容）。

## 15. 后续（未纳入第一版）

- `edit_text` / `apply_patch`（fs 契约扩展，需 ABI +1）
- 执行前的人工审批门禁（`harness:event` 可取消事件）
- 模型可见的拒绝标记与同轮次升级提示（借鉴 DSH 的 `[sandbox: ...]`）
- Windows 完整后端（受限令牌 + Job Object）与 ACL 写入授权（workspace SID / 每会话私有临时目录）
- bwrap 拒绝方言自动分类（区分"被沙箱拒绝"与"命令自身失败"）
- 流式输出（stderr/stdout 实时推送）
- 插件接替 `harness:fs`（虚拟/远程文件系统）与 `harness:exec`（非主流 OS / 容器 / 远程执行器）
- macOS Seatbelt 后端

## 16. 参考

- DeepSeek Harness 源码（本地 checkout，仅作思路参考）：
  - `packages/fs/fs-sandbox/`（文件策略围栏与 containment）
  - `packages/fs/tool-fs/src/sandbox.ts`（工具层策略解析与拒绝标记）
  - `packages/sandbox/sandbox/`（执行 seam）
  - `packages/sandbox/sandbox-local/`（bwrap / Landlock / Seatbelt / Windows ACL 后端链）
  - `packages/shell/bash-sandbox/`（受限执行消费方）
- 本仓库：[harness 模块](/harness)、[服务接口参考](/service-api)、[对话循环与 TUI 代理](/harness-agent-loop)

## 17. 实施记录（2026-11-03）

### 17.1 新增 / 改动的文件

```text
harness-api/src/sandbox/mod.rs        策略：模式 / 可写根 / Enforcement（新）
harness-api/src/sandbox/fs.rs         文件契约（新）
harness-api/src/sandbox/exec.rs       执行契约（新）
harness-core/src/sandbox/mod.rs       沙箱子系统入口：策略 / fs / exec（新）
harness-core/src/sandbox/policy.rs    PolicyResolver + 路径展开与校验（新）
harness-core/src/sandbox/containment.rs  解析目标 + 包含判定（新）
harness-core/src/sandbox/audit.rs     审计sink（新）
harness-core/src/sandbox/fs/mod.rs    FsHub：围栏 + 本地 I/O + 审计（新）
harness-core/src/sandbox/fs/local.rs  原子写（新）
harness-core/src/config/              sandbox 段（新增 config/sandbox.rs + config/exec.rs）
harness-core/src/main.rs              策略装配 / 注册 harness:fs 与 harness:exec（改）
harness-core/src/sandbox/exec/        执行能力：mod / runner / bwrap / landlock /
                                      windows / process / probe / settings（新）
```

### 17.2 落地时对设计做的取舍（需要知道）

1. **`writable_roots` 放契约层**：原设计放在宿主 `sandbox/`，但插件接替实现依赖不到 bin crate，
   两边又要"同一真源"，所以上移到 `harness-api`。单测同时钉住两条路径的派生结果。
2. **`/tmp` 可写是设计行为**：`workspace-write` 包含平台临时区；文件围栏与 exec 绑定一致。
   验收测试因此把"区外"放在 `target/` 下（见风险 9）。
3. **Windows 只落 fail-closed 骨架**：`windows.rs` 明确报"尚未落地"，不假装 `Partial` 隔离已经成立；
   `cargo check --target x86_64-pc-windows-gnu` 通过，`--target x86_64-pc-windows-msvc`
   因本机缺 MSVC 链接工具链与 `ring` 的交叉编译前置而无法完成。
4. **bwrap 不挂 `--tmpfs /tmp`**：临时区已是可写根，用 `--bind` 保证 fs 与 exec 同源。
5. **Landlock 的 `/dev` 单独放行 `WRITE_FILE`**：`/dev/null` 等固定接收器必须可写；
   其余写权限仍按 `writable_roots` 授权。
6. **超时 / 输出上限由部署配置封顶**：`exec.timeoutMs`、`exec.outputKb` 是上限，
   调用方只能收紧不能放大；0 表示用默认值。
7. **审计文件在宿主启动时创建**：便于尽早暴露"数据目录不可写"，代价是没发生变更时也会有一个空文件。
8. **`readDeny` 在所有模式下生效**：它是部署侧的硬拒绝名单，不受 `danger-full-access` 影响。
9. **全权模式不经过任何后端**：`danger-full-access` 直接 spawn，`backend = "direct"`，
   `enforcement = Full`（"没有承诺要管控的效果"），与"后端缺失 → `Unavailable`"严格区分。
10. **执行能力从插件改回宿主内置**：主流平台开箱即用；`harness:exec` 仍是服务，插件可按优先级接替。
    配置直接读宿主的 `AppConfig`，不再需要"插件另读一份"；`ABI_VERSION` 当前为 1（开发阶段固定）。

### 17.3 验收命令与结果

```bash
cargo test  --manifest-path anon_harness/Cargo.toml
cargo clippy --manifest-path anon_harness/Cargo.toml --all-targets
cargo fmt --manifest-path anon_harness/Cargo.toml --all -- --check
cargo build --manifest-path anon_harness/Cargo.toml   # 必须先构建：-- __none__ 不会重建示例插件
cargo run --manifest-path anon_harness/Cargo.toml -p harness-core -- __none__
cargo check --manifest-path anon_harness/Cargo.toml --workspace --target x86_64-pc-windows-gnu
```

- 测试：355 通过 / 0 失败 / 3 忽略；clippy 零告警；fmt 无差异；
- 启动链路：示例插件加载，内置执行器完成探测，`harness:exec` 出现在服务表，能力行如 1.1 所示；
- 真机隔离：bwrap 与 Landlock 各自跑通"区内写成功 / 区外写失败且无残留 / 超时被杀"；
- Windows：`x86_64-pc-windows-gnu` 交叉 check 通过（`msvc` 受本机工具链限制，见 17.2-3）。

### 17.4 下一步

- **P4**：对话循环 / 工具层落地后，把 read / write / edit / bash 全部改走 `harness:fs` 与 `harness:exec`；
- 审批门禁：执行前发可取消事件（`harness:event` 已具备），实现"升级后重试"；
- Windows：补受限令牌 + Job Object，再做 ACL 写入授权与交叉 msvc 验证；

### 17.5 审查修复（2026-11-04）

本轮对沙箱实现做了一次全量 code review（契约层 / 围栏核心 / fs 中间层 / exec 后端 / 宿主接入），
先修 P0 四项：

| 问题 | 修复 |
| --- | --- |
| 超时后读线程 `join` 无上限 → `exec` 可被逃出进程组的孙进程永久挂死 | 读端非阻塞（Unix）+ 停止位 + `CAPTURE_GRACE`（200ms）有界收尾；stdin 写线程不 join |
| bwrap 自身继承调用方环境 → `LD_PRELOAD` 在宿主权限下生效 | launcher 用最小环境（`PATH` / `LC_ALL`），调用方环境改走 `--clearenv` + `--setenv` |
| `readDeny` 判定失败被吞成"未命中" → 名单写错即静默失效 | 词法命中优先 + 文件身份兜底；条目不可解析时配置期报 `PolicyError`、运行期报 `InvalidPath` |
| 删除/改名源端解引用符号链接 → 删掉链接目标而非链接 | 新增 `TargetKind::Entry` + `containment::resolve_entry`（父目录 canonicalize、末级原样）；`remove_dir` 对目录链接改用 `unlink` |

配套验证：宿主启动链路实测无回归（`bwrap（Full）` 探测仍通过）；
`cargo test` **330 通过 / 0 失败 / 4 忽略**（core 250，新增 16 例覆盖上述四条）；
`cargo clippy --all-targets` 零告警；`cargo fmt --check` 无差异。

仍未修（P1，见 §11.1 与 §14）：bwrap 无 `--unshare-net`、Landlock 的 `Full` 判定、
读校验与 I/O 用不同路径、`stat` / `list` 无 policy 槽位、相对路径锚点、测试环境 gate。
- bwrap 拒绝方言分类：把"被沙箱拒绝"与"命令自身失败"分开，便于工具层渲染提示。
