# 服务接口（harness-api 公开接口）

> **覆盖范围：`harness-api` 的公开接口**（插件作者视角）。
> 宿主侧另有一份进程内入口，属于 `harness-core` 的 crate 内实现、**不是公开契约**，
> 只在第 8 节一句话带过。
>
> 实现位置：`anon_harness/harness-api/src/service/`；跨 dylib 的底层类型在 `anon_harness/harness-api/src/abi.rs`。
> 契约版本 `ABI_VERSION = 1`（开发阶段固定值；定义在 `harness-api/src/lib.rs`，约束整个宿主 ⇄ 插件契约）。
> 逐项签名与 rustdoc 示例见
> `cargo doc --manifest-path anon_harness/Cargo.toml --open`。

## 1. 这套机制解决什么

宿主做三件事：加载插件、维护服务注册表、转发查找请求；同时为事件、模型目录、提供商、
文件、执行、工具、启动代理、包目录与系统提示提供默认件。**业务能力由插件以服务形式提供**，插件之间通过接口互相取用 ——
插件注册同名身份即可接替默认件，宿主自己要用服务也经服务表取。

```
插件 A ──register::<dyn UserService>(context, &IMPL)──▶ 宿主注册表 ──get::<dyn UserService>(context)──▶ 插件 B
                                                   ▲
                                        接口名 = "example:user"
```

关键设计：**接口类型就是 key**。注册的是「实现」，查找的是「接口」，
所以换实现时使用方代码一个字都不用改。

## 2. 快速开始

### 第 1 步：定义接口，并在 `dyn` 类型上挂接口名

```rust
use harness_api::NamespacedKey;
use harness_api::service::ServiceInterface;

/// 服务接口：长什么样由它决定。
pub trait UserService {
    fn display_name(&self, id: &str) -> String;
}

/// 身份挂在 `dyn` 类型上（命名空间 + 接口名）—— 实现类型不参与服务表。
impl ServiceInterface for dyn UserService + 'static {
    const NAME: NamespacedKey = NamespacedKey::new("example", "user");
}
```

> 为什么挂在 `dyn` 上：注册的是实现、取用的是接口，换实现时使用方代码不用改。
> 而 `ServiceInterface` 本身不是被存储的 trait（被存的是 `dyn UserService`），
> 所以关联常量可以留在它身上 —— 容器型服务（proxy / tool / provider / pack）也是这样，
> 只是它们的条目 key 由能力 trait 自带的 `name()` / `kind()` / 名字字段给出（见第 8 节）。

真实项目里这个 trait 属于**服务提供方发布的接口包**（独立 crate），
由宿主、插件 A、插件 B 共同依赖；示例放在插件内只是为了少一个 crate。

### 第 2 步：实现接口并注册

```rust
use harness_api::NamespacedKey;
use harness_api::plugin::{LogLevel, Plugin, PluginMeta};
use harness_api::service::{self, ServiceInterface};

struct SimpleUserService;

impl UserService for SimpleUserService {
    fn display_name(&self, id: &str) -> String {
        format!("用户 {id}")
    }
}

/// 必须是 `'static`：句柄会跨 dylib 长期存活。
static USERS: SimpleUserService = SimpleUserService;

struct MyPlugin;                       // unit struct；上下文由宏自动保存

impl Plugin for MyPlugin {
    const PLUGIN_META: &'static PluginMeta = &PluginMeta {
        name: "my-plugin",
        depends: &[],
        soft_depends: &[],
    };

    // on_load 可省略（默认空实现）；需要加载期准备时才实现，不用管保存

    fn on_disable(&self) {}

    fn on_enable(&self) {
        let context = self.context();  // 宏生成的访问器
        if !service::register::<dyn UserService>(context, &USERS) {
            context.log(LogLevel::Error, "注册失败：宿主未就绪");
            return;
        }
    }
}

harness_api::export_plugin!(MyPlugin);
```

### 第 3 步：按接口取用

```rust
use harness_api::service;

// 另一个插件（或同一插件的其他时机）；`context` 用 self.context() 取
let users = unsafe { service::get::<dyn UserService>(context) }
    .expect("接口未注册");
println!("{}", users.display_name("42"));   // 不管注册的是哪个实现，都会分发过去
```

## 3. 公开接口参考

模块：`harness_api::service`

| API | 签名 | 说明 |
| --- | --- | --- |
| `ServiceInterface` | `trait { const NAME: NamespacedKey }` | 由 `dyn 接口类型` 实现；身份 = 命名空间（通常是插件名）+ 接口名 |
| `NamespacedKey` | `const fn new(key, name)` / `key()` / `name()` | 注册身份；`to_string()`（由 `Display` 提供）得到 `hello:greeter` 形式，也能直接放进 `{}` |
| `register` | `fn register<I: ?Sized + ServiceInterface>(context: &PluginContext, service: &'static I) -> bool` | 注册服务实现；`true` = 被接受 |
| `get` | `unsafe fn get<I: ?Sized + ServiceInterface>(context: &PluginContext) -> Option<&'static I>` | 按接口取回引用；未注册返回 `None` |
| `context.log` | `fn log(&self, level: LogLevel, message: &str)`（`PluginContext` 的方法） | 写一条插件日志；格式与去处由宿主日志系统决定 |

配套公开类型：`harness_api::RawService`（类型擦除句柄，见第 7 节）、
`harness_api::plugin::Logger` / `LogLevel`（日志器契约）。

**注册时机**：上下文只在 `on_load` 传入一次，由 `export_plugin!` 自动保存；之后
`on_enable` / `on_disable` 用 `self.context()` 取。惯例是在 `on_enable` 里注册
（对应「启用才提供服务」）。

**返回值语义**：宿主返回码 `0` 视为接受、其他值视为拒绝。注册被拒不会 panic。

**`get` 的 `# Safety`**：`I` 必须与**注册时使用的接口类型**一致。
同一个身份下用不同类型取 = 类型混淆（未定义行为），编译器无法帮你检查。

## 4. 可运行的示例代码

两个示例都在 `anon_harness/harness-api/examples/`，只用上面的公开接口：

```bash
# 定义接口 → 挂接口名 → 类型擦除句柄往返（纯内存语义，可直接断言）
cargo run --manifest-path anon_harness/Cargo.toml -p harness-api --example service_interface

# 插件骨架：元数据 + 生命周期 + 注册 / 取用
# 注意：非宿主进程里注册会返回 false，这正是「没有宿主就没有服务表」的预期行为
cargo run --manifest-path anon_harness/Cargo.toml -p harness-api --example plugin_skeleton
```

被宿主**真实加载**的完整插件见 `anon_harness/harness-example-plugin/`：

```bash
cargo run --manifest-path anon_harness/Cargo.toml -p harness-core   # 宿主加载它，看到注册与启用的全过程
```

> rustdoc 里的示例同样是可编译的：宿主交互类用 `no_run`（保证编译），
> 纯语义类直接运行并断言。`cargo test -p harness-api` 会一并执行它们。

## 5. 身份与接替规则

服务身份是 `NamespacedKey`：**命名空间（通常是插件名）+ 接口名**，落表时拼成 `hello:greeter`。
两个插件都叫 `greeter` 也不会互相顶替 —— 这正是命名空间要解决的问题。

**接替规则**：同一个身份重复注册时，**后注册者覆盖**（宿主内部按 `priority >= 现有` 判断，
而 api 侧一律用 `Priority::Normal`，所以实际效果就是"后注册者胜"）。
因此 `register_with` 这类指定优先级的方法**已经删除** —— 用不到。

> 优先级字段仍在注册表内部保留（`Priority` 五档，api 侧固定用 `Normal`），但已不暴露给调用方。

## 6. 完整示例：两个插件通过接口协作

**接口包（`user-api` crate）**

```rust
use harness_api::NamespacedKey;

pub trait UserService {
    fn display_name(&self, id: &str) -> String;
}

impl harness_api::service::ServiceInterface for dyn UserService + 'static {
    const NAME: NamespacedKey = NamespacedKey::new("example", "user");
}
```

**提供方插件**

```rust
use harness_api::service::{self, ServiceInterface};
use user_api::UserService;

struct SimpleUsers;

impl UserService for SimpleUsers {
    fn display_name(&self, id: &str) -> String {
        format!("用户 {id}")
    }
}

static USERS: SimpleUsers = SimpleUsers;

impl Plugin for UserPlugin {
    fn on_enable(&self) {
        service::register::<dyn UserService>(self.context(), &USERS);
    }
    // …
}
```

**消费方插件（只依赖接口包，不依赖提供方实现）**

```rust
use harness_api::service;
use user_api::UserService;

fn show(context: &PluginContext, id: &str) -> String {
    unsafe { service::get::<dyn UserService>(context) }
        .map(|users| users.display_name(id))
        .unwrap_or_else(|| "（用户服务不可用）".to_string())
}
```

**接替实现（后注册者胜出）**

```rust
use harness_api::service;

// 先注册的实现被后来的顶掉：之后所有 get::<dyn UserService>(context) 都拿到 FANCY_USERS，
// 消费方代码一个字都不用改
service::register::<dyn UserService>(context, &FANCY_USERS);
```

## 7. 底层公开类型（插件作者通常不直接用）

这些类型是公开的，但属于宏与宿主实现之间的通道；正常写插件不需要碰。

上下文里携带的管理器（`PluginContext::services()`）：

```rust
pub trait ServiceManager: Send + Sync {
    fn register(&self, key: NamespacedKey, service: RawService, priority: Priority) -> bool;
    fn get(&self, key: NamespacedKey) -> RawService;
}
```

方法刻意**非泛型**（trait object 不能带泛型方法）：泛型入口在 `service::register::<dyn I>` /
`service::get::<dyn I>` 里，它们先算 `I::NAME`、擦除句柄，再转调管理器。
`get` 未命中返回 `RawService::NULL`；日志不在管理器里，用 `context.log(...)`。

> **条目不是服务**：`ServiceManager` 只认「接口类型」，一条接口同时只有一个实现在位。
> 启动代理、工具、提供商这类「按名字取用多个条目」的能力，走各自的服务（`harness:proxy` /
> `harness:tool` / `harness:provider`）：服务表里放的是**容器**，容器再按名字登记条目。
> 容器与普通服务一样经 `service::get::<dyn XxxService>()` 取用，没有第二套 ABI 通道。

类型擦除句柄 `harness_api::RawService`：

| API | 说明 |
| --- | --- |
| `store<T: ?Sized>(&'static T) -> RawService` | 存下 `'static` 引用（注册时一次性占用 8 字节槽位） |
| `unsafe load<T: ?Sized>() -> Option<&'static T>` | 取回引用；空句柄返回 `None`。**必须用存进去时的同一类型** |
| `is_null()` / `NULL` | 是否空句柄 |

## 8. 机制内部：宿主侧入口与容器型服务（**不是本文档的公开 API**）

`harness-core` 里还有一份进程内入口（`service::{register, get}` 与 `SERVICE_REGISTRY`），
直连 service 表、不过 C ABI，可见性限于 crate 内，用于转发与诊断。
它**不构成契约**，插件作者不应依赖；模块设计见 [harness 模块](/harness)。

**容器型服务**（启动代理、工具、提供商、包目录）不是「另一套东西」，而是服务表里的一条普通服务
（系统提示容器 `harness:prompt` 同形，只是它的段名带保留规则，见下）：

| 服务 | 契约 | 条目 key | 插件用法 |
| --- | --- | --- | --- |
| `harness:proxy` | `Proxy` + `ProxyService` | `Proxy::name()` | `service::get::<dyn ProxyService>()` → `register(&IMPL, "<插件名>")` |
| `harness:tool` | `Tool` + `ToolService` | `Tool::name()` | 同上，第 2 参是注册来源 |
| `harness:provider` | `Provider` + `ProviderService` | `Provider::kind()` | `register(&IMPL, "<插件名>")`；宿主按配置调 `load(kind, spec)` |
| `harness:pack` | `Pack` + `PackService` | `(PackKind, Pack::name)` | `register(&PACK)`；正文由宿主 `use_pack` 注入，模型不能激活 agent kind |
| `harness:prompt` | `PromptSection` + `PromptService` | `PromptSection::name`（`agent` / `catalog` 是宿主渲染的块，同名注册被拒） | `register(&SECTION)`；宿主决定槽位顺序与拼接，插件只提供正文 |

```rust
use harness_api::provider::ProviderService;

let Some(providers) = (unsafe { service::get::<dyn ProviderService>(context) }) else {
    return;
};

// 与内置同名的 kind 即接替；覆盖会打印「谁覆盖了谁」
providers.register(&MY_PROVIDER, "my-plugin");
```

> 为什么是容器而不是「每个条目一条服务」：服务表是「接口类型即 key」，一条接口只有一个
> 实现在位；而代理 / 工具 / 提供商的条目集合是**运行期动态**的（名字来自代码或配置），
> 逐条注册要么给每个条目造静态接口类型，要么给服务表加按名注册的旁路。容器把动态性收在
> 表里，服务表只多一条固定身份，登记来源也就能在覆盖时打印出来。

## 9. 已知限制

1. **没有服务注销**。表上只有 `register` / `get`，没有 `unregister` ——
   插件停用后它的服务仍留在表里。因此**不要在服务句柄还可能被取用时 `dlclose` 插件库**，
   否则句柄会变成悬垂引用（Rust 侧不会报错，只会是未定义行为）。
2. **没有服务版本协商**。两个插件注册同名身份时后注册者覆盖，宿主察觉不到冲突。
3. **命名空间没有强制校验**。身份由 `NamespacedKey`（命名空间 + 名字）组成，
   约定是"命名空间用插件名"，但宿主不会检查你有没有照做。
4. **没有依赖注入**。服务取用是「主动查找」（`get`），不支持构造函数注入。
5. **导出参数不支持**。服务只能按接口类型整取，没有「按名字取某一个实现」。

## 10. 排查清单

| 现象 | 常见原因 |
| --- | --- |
| `register` 返回 `false` | 宿主未加载插件（`plugin_entry` 未执行）→ 检查 `export_plugin!` |
| `get` 返回 `None` | 接口名不一致（`ServiceInterface::NAME` 写错/大小写不同）；提供方尚未 `on_enable` |
| 取回的引用调用后崩溃 | 类型混淆：用不同类型查了同一接口名；或提供方已被 `dlclose` |
| 日志里没有插件输出 | 上下文缺日志器时 `context.log` 静默丢弃（正常流程不会发生，宿主总会传日志器）；或级别过滤掉了（`HARNESS_LOG=warn`） |

## 11. 变更纪律

- 服务接口的**源码级**变更（`ServiceInterface`、`service::*` 的签名）影响所有插件源码；
- `RawService` / `PluginContext` / `PluginVTable` 的**布局级**变更属于 ABI 破坏 ——
  跨边界结构体字段、枚举判别式、能力 trait 的 vtable 槽位一旦变化，必须**同批重建宿主与全部插件**
  （开发阶段 `ABI_VERSION` 固定为 1，不递增；沿革见 `lib.rs` 注释）；插件产物不跨构建复用；
- 服务实现本身可以随意替换 —— 这正是「接口即 key」要买到的东西。
