# Python 环境与 uv

Python 依赖统一在 `pyproject.toml` 声明，`uv.lock` 保存解析结果及下载校验信息。
`.python-version` 选择 Python 3.13；uv 自动创建项目 `.venv`，无需手动激活。
仓库同时提交这三个文件，`.venv/` 和机器上的 uv 缓存不提交。

## 安装和运行

先按 [uv 官方安装说明](https://docs.astral.sh/uv/getting-started/installation/) 安装 uv。
在项目根目录执行：

```powershell
# 常用桌面功能：Live2D、语音、搜索、OCR、记忆索引、QQ、PDF 与密钥环
uv sync --locked --extra full
uv run --locked --extra full main.py
# 等价的项目命令
uv run --locked --extra full personai
```

`personai-assistant-py` 也是同一入口的兼容命令。

全新安装还需在 `ui/` 执行 `npm ci` 和 `npm run build`。前端继续由 npm 和
`ui/package-lock.json` 管理。uv 的锁文件只管理 Python 依赖，不包含模型权重、音色或 Live2D 素材。

轻量安装用 `uv sync --locked`。可组合功能，例如：

```powershell
uv sync --locked --extra memory --extra speech
uv run --locked --extra memory --extra speech main.py
```

`uv sync` 默认精确同步：省略以前选择的 extra，会移除它独有的包。
请在同步时保留需要的 extras，或使用 `--inexact` 保留额外包。`uv run` 默认不会移除额外包；
显式写出 extras 能让同一命令在新电脑上安装出相同功能。

`full` 不含 Laya/PyTorch、本地向量模型依赖，也不含打包工具。需要本地决策接口时，显式运行
`uv sync --locked --extra full --extra decision`。Windows/Linux 的 torch 从官方 CPU 索引安装，
模型仍按原有开关和首次使用策略加载；不要用 `--all-extras` 代替日常安装命令。

## 可选本地向量模型

源码运行可增加 `local-memory`，使用 CPU 上的中文小模型生成记忆向量：

```powershell
uv sync --locked --extra full --extra local-memory
uv run --locked --extra full --extra local-memory python -m personai.memory.local_embeddings download
uv run --locked --extra full --extra local-memory main.py
```

`local-memory` 包含原有 `memory` 索引依赖和 FastEmbed；无需安装 PyTorch。
模型权重单独下载，普通启动只读取本地文件，不自动联网下载。
后续精确同步应保留 `--extra local-memory`，或添加 `--inexact`，避免移除这项依赖。
接口、凭据和召回开关的设置见 [长期记忆](long-term-memory.md#本地中文小向量模型源码运行)。
当前便携构建不提供本地向量工作进程入口，也不捆绑这些模型权重和推理依赖。

## 只运行静态检查

```powershell
uv run --locked --only-group lint tools/check.py
```

该命令只要求 lint 组及其传递依赖；新环境不安装应用本体、PySide6 或可选模型能力。
`--group lint` 会同时包含项目核心依赖，不能替代这里的 `--only-group lint`。
pre-push 与 Actions `static` job 使用同一入口；钩子安装方法见根目录 `CONTRIBUTING.md`。
检查不运行业务测试，也不启动桌面应用。

## 测试和打包

全新克隆可运行 `uv lock --check` 核对依赖锁文件。独立测试、运行器与冒烟脚本仅留本地，
以下测试命令要求本机已有套件；缺少时记录为未执行，详见 [开发规范](development-standards.md#6-按影响范围验证)。

```powershell
uv run --locked --extra full tools/run_tests.py
uv run --locked --extra full tools/run_tests.py tests.test_conversation_bridge tests.test_qq_channel
uv run --locked --extra full tools/smoke_memory_index.py
```

测试运行器按模块创建子进程和临时数据目录，结束时打印报告位置；`--jobs` 可调整并行数。
窗口和模型相关回归使用模拟调用，不依赖真实聊天历史。前端有本地测试文件时在 `ui/` 执行 `npm test`。

Windows 打包配置与脚本随仓库提供，不依赖本地测试或 `knowledge/`，也不会收录该笔记目录：

```powershell
powershell -ExecutionPolicy Bypass -File tools/build_portable.ps1 -Features live2d,speech,memory
```

构建脚本会先用 `uv sync --locked --group build --inexact` 安装 PyInstaller 和指定 extras，
再从 `.venv` 执行打包；`--inexact` 保留开发环境的其他能力，实际打包内容仍由 `-Features` 控制。
传入 `-Python` 时使用指定解释器，不自动管理那个环境的依赖。

打包后脚本把受限插件运行时放进 `dist/PersonAI/runtime/python-3.13.17/`（见 [0008](decisions/0008-windows-sandboxed-plugin-execution.md)）。
构建不联网，需要事先把官方压缩包放到 `build/vendor/python-runtime/python-3.13.17-embed-amd64.zip`：
下载地址 `https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip`，
SHA-256 `9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38`。
缺少压缩包，或压缩包、解压结果与 `personai/plugins/bundled_runtime.py` 中的清单不符时，构建停止。

## 维护依赖

```powershell
uv add 包名
uv add --optional memory 包名
uv add --group build 包名
uv lock --upgrade-package 包名
uv sync --locked --extra full
```

修改依赖后同时提交 `pyproject.toml` 与 `uv.lock`，再运行相关回归。
`--locked` 会在声明和锁文件不一致时失败；不要改成 `--frozen` 来跳过这一检查。
需要给旧工具提供 requirements 格式时，从锁文件导出：

```powershell
uv export --locked --extra full --format requirements-txt --no-emit-project --output-file requirements-export.txt
```

旧的 `requirements*.txt` 手写清单已经移除，导出文件只是兼容产物，不能反过来成为依赖来源。
旧 `venv/` 保留供迁移回退，今后的启动、测试和打包使用 `.venv/`。
用户配置仍在原有数据目录；切换 Python 环境不会迁移或重建聊天数据库。

MinerU 保持独立的 `venv-mineru/`：它与主环境的 Python/模型依赖不同。
现有 `tools/setup_mineru.ps1` 已通过 uv 管理该独立环境，其版本不受主项目 `uv.lock` 约束。
