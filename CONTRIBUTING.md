# 参与 PersonAI 开发

开始改动前，先读 [开发与协作规范](docs/development-standards.md)，再用
[代码结构与开发入口](docs/project-structure.md) 确认模块归属。
规范面向人工贡献者和 AI 编码助手；`AGENTS.md` 是给编码助手的简明入口。

## 准备环境

主模块使用 uv、Python 3.13 和 npm。前端建议使用 Node.js 22.12+ 的 22.x
或更新的受支持 LTS 版本，并满足依赖的 `engines` 要求。
在仓库根目录执行：

```powershell
uv sync --locked --extra full
npm --prefix ui ci
npm --prefix ui run build
uv run --locked --extra full main.py
```

`full` 安装常用桌面能力，不包含 Laya/PyTorch 或打包工具。
只开发核心时可用 `uv sync --locked`；按功能选择 extras 见
[Python 环境与 uv](docs/python-environment.md)。启动桌宠会使用本机配置，自动化测试应使用下述隔离运行器。

在 Windows PowerShell 中若 `npm.ps1` 被执行策略阻止，可将命令里的 `npm` 替换为 `npm.cmd`（例如 `npm.cmd --prefix docs run build`），无需修改系统执行策略。

Rust `anon_harness/` 独立构建。使用支持 Rust 2024 edition 且满足锁定依赖要求的
stable 工具链；Windows 的 MSVC 目标还需要 Visual Studio C++ 构建工具和 Windows SDK。
只修改 Python 或 Web 界面不需要安装 Rust。

```powershell
rustc --version
cargo --version
cargo build --manifest-path anon_harness/Cargo.toml --workspace --locked
```

## 完成一次改动

1. 查看 `git status` 与相关模块文档，说明要解决的问题、预期行为和涉及目录。
2. 将一个目的的实现和文档放在同一改动中，并记录回归结果；独立测试文件、验证脚本和报告留在本地。格式整理和依赖升级尽量单独提交。
3. 按下表验证受影响部分，完成开发规范的[提交前维护性检查](docs/development-standards.md#_9-提交前维护性检查)，检查 `git diff --check` 与最终差异。
4. 提交 PR 时填写仓库模板，列出实际执行的命令、结果和未验证原因。
   API、数据格式或 ABI 变化还需说明兼容与迁移方式。

Python 套件位于本地 `tests/`，前端测试保留在 `ui/src/` 对应模块旁。
独立 Python/前端测试及 `tools/run_tests.py`、`tools/smoke_*.py`、`tools/benchmark_*.py`
不随仓库发布；下表的测试命令只适用于保留了本地套件的开发环境。
全新克隆可构建前端、文档和 Rust；缺少测试套件时记录限制，并检查受影响的实际行为。
现有 Rust 源码内嵌测试保留，`cargo test` 可照常执行。

测试规模按行为风险决定，不设文件数、用例数或覆盖率硬指标。先复用或补充现有用例，
可逆且影响小的修改不新增自动化测试；日常运行受影响模块，公共基础设施、依赖或广泛跨模块改动再运行全量套件。
新增与精简原则见 [开发规范](docs/development-standards.md#测试规模与新增条件)。

| 改动范围 | 从仓库根目录执行的验证 |
| --- | --- |
| Python 代码（提交前） | `uv run --locked --group lint tools/check.py`：ruff 缺陷规则、分层约定与导入环上限，只拦新增问题 |
| Python 业务代码 | `uv run --locked --extra full tools/run_tests.py tests.test_conversation_bridge`（此处为会话桥接示例，换成受影响模块） |
| Python 公共基础设施或跨模块行为 | `uv run --locked --extra full tools/run_tests.py` |
| `ui/` | `npm --prefix ui run build`；有本地套件时另执行 `npm --prefix ui test` |
| `anon_harness/` | `cargo test --manifest-path anon_harness/Cargo.toml --workspace --locked`，以及修改 crate 的编译、文档与格式检查，详见规范 |
| `docs/` 或文档站导航 | 首次 `npm --prefix docs ci`，再执行 `npm --prefix docs run build` |
| Python 依赖 | `uv lock --check` 与受影响模块回归；同时提交依赖声明和锁文件 |

测试通过以实际输出为准。缺少工具链、模型、设备或网络时写明限制；
文档改动通常验证链接和文档构建即可，不要求重新运行所有应用测试。

## 提交与评审

提交标题沿用仓库习惯：`类型(范围): 具体变化`，例如：

```text
fix(admin): 修复切换语音页后试听未停止
feat(harness): 为代理注册补充冲突提示
docs: 补充开发与协作规范
```

常用类型为 `feat`、`fix`、`refactor`、`test`、`docs`、`chore`。
标题和正文可用中文或英文，说明具体行为即可。
提交说明、PR 和测试样例只写通用功能，不写用户的学校、地区、学历、具体学习目标或私人经历；
例如使用 `feat(study): 增加学习资料导入`。个人配置、`knowledge/` 笔记与学习资料留在本地。
独立测试和验证脚本由 `.gitignore` 排除，不用 `git add -f` 绕过；在 PR 中记录验证结果即可。
`packaging/` 保留在仓库中，用于 Windows 构建；打包配置不收录根目录 `knowledge/`。
同步贡献者改动前保存本地工作，检查依赖清单及锁文件冲突，并重新运行相关验证。
需要改变模块边界时，在 PR 中先讲清楚原因与契约，再同步更新架构文档。
