# 感知库

代码监听、屏幕感知和桌面环境读取位于 `personai/perception/`，
由 `personai/services/` 在主进程内启停。原 `sidecar/` 已并入此包。

| 模块 | 职责 | 生命周期入口 |
| --- | --- | --- |
| `code_watcher/` | 文件监听、变更摘要和代码上下文 | `CodeWatcherService` |
| `vision_watcher/` | 截图、变化检测和视觉摘要 | `VisionWatcherService` |
| `active_window.py` | 活跃窗口信息 | 环境感知服务 |
| `anti_cheat.py`、`anti_cheat_coordinator.py` | 防护状态识别与感知暂停协调 | 应用启动接线 |
| `context_provider.py` | 按新鲜度读取并渲染工作上下文 | 提示词构造 |
| `vision_retry.py` | 视觉请求失败后的重试策略 | 视觉服务 |

配置继续读取 `.personai/sidecar-config.json`，输出仍为
`.personai/code-context.json` 和 `.personai/vision-context.json`。
这些数据文件无需随源码目录迁移。

屏幕感知默认关闭；本地 OCR 降级只有显式开启
`vision_watcher.ocr_fallback_enabled` 后才使用。
依赖统一由根目录 `pyproject.toml` 和 `uv.lock` 管理。

本地回归位于 `tests/perception/`，不加入 Git。已有套件时运行：

```powershell
uv run --locked --extra full tools/run_tests.py tests.perception.code_watcher.test_config tests.perception.vision_watcher.test_config
```

更完整的职责与边界见 [代码结构](../../docs/project-structure.md)，
诊断与性能说明见 [性能与资源诊断](../../docs/performance-and-diagnostics.md)。
