# PersonAI 编码助手约定

本文件适用于整个仓库。完整规范见 [开发与协作规范](docs/development-standards.md)，
环境和交付流程见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 开始工作

- 先查看 `git status`、相关实现和测试。保留用户及其他贡献者的现有改动。
- 按任务涉及的目录阅读模块文档，使用当前源码核对文档描述；路线图中的待办不是实现证据。
- 改动围绕当前目标展开。发现其他问题可记录，避免顺手重构、升级依赖或全库格式化。

## 模块边界

- 主模块是 `main.py`、`personai/` 与 `ui/`；感知库位于 `personai/perception/`。
  `anon_harness/` 是独立 Rust workspace；Python 与 Rust 的通信契约尚未定型。
- `personai/agent/harness.py` 属于 Python 任务系统，不等同于 Rust `anon_harness/`。
  历史模型层原型仅保留在 Git 历史提交 `fd9a3c7`，新增能力一律放入活跃模块。
- `personai/` 顶层只保留 `app.py`、`config.py` 和 `__init__.py`；业务代码进入对应职责目录，不在顶层继续堆放模块。
- 渠道放 `channels/`，模型接入放 `providers/`，语音放 `speech/`，感知放 `perception/`，提示词放 `prompts/`；其余归属见目录文档。
- 新子包的 `__init__.py` 不聚合导出业务对象；移动模块时同步实际导入、动态路径、资源加载与本地测试，不增加旧路径转发壳。
- Agent Host/Runtime 保持无 Qt 窗口依赖；界面投递命令、渲染事件，业务生命周期由服务管理。
- 桌宠空间使用 `ui/src/bridge/` 的 WebChannel 契约；Web 后台使用
  `ui/src/admin/api.ts` 和 `personai/admin/` 的 HTTP 接口。预览 mock 不进入真实运行路径。
- Rust ABI 变更须检查版本、布局、所有权、panic 和动态库生命周期；
  现有 `RawService` 的 unsafe 约束不能被当成通用稳定 ABI 保证。

## 维护性与演化

- 新增代码及当前迁移边界遵循 [维护性约束](docs/development-standards.md#_8-代码维护性与演化约束)；按职责、依赖和生命周期拆分，不按行数机械切割，也不新增只转发的层。
- 全局服务解析集中在组合入口；业务依赖显式传入，状态有唯一权威所有者。旧 getter 和反向依赖是需记录移除条件的过渡债，不继续扩散。
- 取消、超时、迟到写入和清理状态必须形成闭环；高风险行为改动必须做针对性回归。提交前完成开发规范第 9 节维护性检查，不为形式合规全库重写。

## 数据与依赖

- Python 测试集中在本地 `tests/`，前端测试按组件就近保留；独立测试文件、`tools/run_tests.py`、`tools/smoke_*.py`、`tools/benchmark_*.py` 及验证报告仅留本地，不加入 Git；现有 Rust 源码内嵌测试保留。
- `knowledge/` 是可选的本地笔记目录，不提交，也不收录到发行包；`packaging/` 是需要提交的构建配置。
- 有本地测试套件时优先使用隔离运行器 `tools/run_tests.py`；禁止拿真实 `.personai/` 配置、聊天记录或密钥做回归样本。
- 提交标题/正文、PR、文档、示例、测试数据和路径仅描述通用功能；不得带入用户的地区、学校、学历、具体考试或其他个人经历。使用合成样例，学习功能统一采用“学习”等通用名称。
- 历史提交也会暴露个人背景；普通新提交不会抹去旧内容。需要重写远程历史时先准备独立副本、备份及验证结果，再取得明确授权。
- 配置改动保留已有字段、默认值和并发版本检查；持久化复用现有存储封装。
- 可选能力按需加载并保留缺失依赖时的降级行为，不因普通启动下载大型模型或调用外部服务。
- Python 使用 `pyproject.toml`、`uv.lock` 和 `.venv/`；不创建另一套手写 requirements。
  `ui/` 和 `docs/` 用各自的 npm 锁文件；Rust 使用 `anon_harness/Cargo.lock`。

## 验证与交付

- 全新克隆不含独立测试套件或验证脚本；缺少时记录验证限制，不强制加入 Git，也不将零测试视为通过。
- 按行为风险决定是否新增测试，不设文件数、用例数或覆盖率硬指标；复用现有用例，可逆且影响小的修改不新增自动化测试，避免只检查源码字符串或复制实现逻辑。
- Python 改动优先运行受影响的本地模块，如 `uv run --locked --extra full tools/run_tests.py tests.test_conversation_bridge`；公共基础设施、依赖或广泛跨模块改动再运行全量套件，Qt 测试保持分进程隔离。
- 前端：`npm --prefix ui run build`；本地有测试文件时另执行 `npm --prefix ui test`。
- Rust：`cargo test --manifest-path anon_harness/Cargo.toml --workspace --locked`；
  公共契约变更还需检查 rustdoc 和示例插件。
- 文档：`npm --prefix docs run build`，必要时先 `npm --prefix docs ci`。
- 按影响范围选择检查。缺工具链或依赖时如实说明，不把未执行或跳过的检查写成通过。
- 行为、接口、默认值与目录变化同步更新对应文档；新增文档页接入导航。
- 交付说明包含改变了什么、验证结果、剩余限制；不要自行推送、发布或清理用户数据。
