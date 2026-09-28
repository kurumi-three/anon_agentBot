# harness 模块（Rust）

`harness/` 是与主模块并列的独立模块，用 Rust 编写，按 cargo workspace 组织。
它不导入 `personai/` 的源码，主模块也不导入 harness 的源码；两个模块各自构建、各自发布产物。

## 目录结构

```text
harness/
  Cargo.toml          workspace 清单（虚拟清单，不产出根包）
  Cargo.lock          workspace 统一锁文件
  harness-api/        对外契约层，库 crate
    Cargo.toml
    src/lib.rs
  harness-core/       可执行入口，依赖 harness-api
    Cargo.toml
    src/main.rs
  target/             统一构建产物（已忽略，不提交）
```

约定：**子目录名与包名保持一致**（`harness-api/` ↔ `harness-api`），包名用小写 kebab-case。
新增 crate 时在根 `Cargo.toml` 的 `members` 中登记**目录名**，引用它的依赖写成
`包名 = { path = "../目录名" }` —— 左侧是包名、右侧是目录路径，改名时两者要分别对应。
子 crate 不单独声明 `Cargo.lock` 与 `target/`，两者一律由 workspace 统一管理。

## 构建与运行

```bash
# 构建整个模块（在仓库根执行）
cargo build --manifest-path harness/Cargo.toml

# 运行可执行 crate
cargo run --manifest-path harness/Cargo.toml -p harness-core

# 仅检查契约层
cargo check --manifest-path harness/Cargo.toml -p harness-api
```

需要在 IDE 中单独打开时，直接打开 `harness/Cargo.toml` 即可；仓库根的项目已注册该 workspace，
无需为 harness 另建 IDE 项目。

## 与主模块的边界

| 事项 | 现状 |
| --- | --- |
| 通信方式 | **待定**（候选：子进程 stdio、本地 HTTP、原生扩展） |
| 契约位置 | 契约定型后落在 `harness/harness-api/src/lib.rs`，并在 `docs/project-structure.md` 登记 |
| 版本协商 | `harness_api::PROTOCOL_VERSION` 占位，协议未定型前保持 `0` |
| 启动方式 | 待定，主模块暂不在启动流程中拉起 harness |

契约定型时需要同步更新：本文件的边界表、`docs/project-structure.md` 的顶层模块表，
以及主模块在 `personai/` 下对应的调用方。

## 命名区分

- `harness/`（本模块）：独立 Rust 模块。
- `personai/agent/harness.py`：主模块内的任务规格与控制子系统，与 Rust 模块无关。
- `docs/agent-harness-architecture.md`：主模块 Agent 任务体系的架构说明，同样与 Rust 模块无关。

## 验证

模块当前没有自动化测试，改动后以构建与运行结果为准：

```bash
cargo build --manifest-path harness/Cargo.toml
cargo run --manifest-path harness/Cargo.toml -p harness-core
```
