# 感知库

代码监听、屏幕感知和桌面环境读取位于 `personai/perception/`，
由 `personai/services/` 在主进程内启停。原 `sidecar/` 已并入此包。

| 模块 | 职责 | 生命周期入口 |
| --- | --- | --- |
| `code_watcher/` | 文件监听、变更摘要和代码上下文 | `CodeWatcherService` |
| `vision_watcher/` | 截图、变化检测和视觉摘要 | `VisionWatcherService` |
| `active_window.py` | 活跃窗口信息 | 环境感知服务 |
| `desktop_privacy.py`、`privacy_coordinator.py` | 用户指定的截图排除、全屏免打扰与感知暂停 | 环境感知服务、截图入口 |
| `context_provider.py` | 按新鲜度读取并渲染工作上下文 | 提示词构造 |
| `vision_retry.py` | 视觉请求失败后的重试策略 | 视觉服务 |

配置继续读取 `.personai/sidecar-config.json`，输出仍为
`.personai/code-context.json` 和 `.personai/vision-context.json`。
这些数据文件无需随源码目录迁移。

屏幕感知默认关闭；本地 OCR 降级只有显式开启
`vision_watcher.ocr_fallback_enabled` 后才使用。
依赖统一由根目录 `pyproject.toml` 和 `uv.lock` 管理。

## 隐私与免打扰

在 Web 管理后台「桌宠 → 隐私与免打扰」设置：

- `privacy.fullscreenDoNotDisturb` 默认关闭。在 Windows 上当前台窗口客户区覆盖所在显示器时，隐藏主桌宠并暂停后台屏幕感知。普通最大化不算全屏；退出全屏时只恢复本次自动隐藏的桌宠，手动显示或隐藏优先。
- `privacy.excludedProcesses` 默认空列表。填写进程名，例如 `notes.exe`；忽略大小写和 `.exe` 后缀，精确匹配，不匹配窗口标题、不支持通配符。前台命中时暂停后台截图；内置窗口截图/OCR 工具也拒绝列表中的目标。它不扫描所有后台程序，不会对其他截图内可见的窗口做逐个遮罩。
- 两项均未设置时不读取前台窗口。启用规则却无法确认前台时暂停后台采集，直到可确认或关闭规则。

设置保存在现有 `app-config.json`；环境服务每 2 秒应用显示状态，后台感知在截图、分析前再次检查。暂停期间不注入既有屏幕摘要，暂停后到达的分析结果丢弃；已经发出的请求无法撤回。此规则不处理用户自行上传的图片。托盘的后台屏幕感知开关与显示/隐藏入口继续可用，免打扰解除不会把用户关闭的感知重新开启。

已移除内置游戏名单和专项拦截。旧 `antiCheatAutoHidePet`、`tools.uiAutomation.denyAntiCheat` 配置不再读取，不转换成新的自动规则，也不主动改写用户配置。界面自动化仍受原有能力开关、授权、进程允许列表、窗口坐标检查和连续失败停止机制约束。

本地回归位于 `tests/perception/`，不加入 Git。已有套件时运行：

```powershell
uv run --locked --extra full tools/run_tests.py tests.perception.code_watcher.test_config tests.perception.vision_watcher.test_config
```

更完整的职责与边界见 [代码结构](../../docs/project-structure.md)，
诊断与性能说明见 [性能与资源诊断](../../docs/performance-and-diagnostics.md)。
