# personAi Assistant - Python Sidecar

「模型/感知/数据」密集型模块集合：截图视觉感知、代码变更监听。

> 历史背景：早期是 TS（Electron）主进程 + 独立 Python 子进程，靠 `.personai/*.json`
> 文件桥交换数据。现在主进程本身就是 Python，这些模块直接被 `personai/services/`
> 下的进程内服务**当库导入**（见 `code_watcher_service.py`、`vision_watcher_service.py`），
> 不再 spawn 子进程。独立运行入口（`__main__.py` / `main.py`）与单独的
> `requirements.txt` 已于 2026-09-22 移除；依赖随 `requirements-core.txt`
> 与 `requirements-vision.txt` 安装。

## 模块

- `code_watcher/` — `watcher.py` 监听活跃项目文件改动，`summary.py` 写
  `.personai/code-context.json`，`config.py` 读配置。主进程经 `CodeWatcherService` 使用。
- `vision_watcher/` — `capture.py` 截图，`summarize.py` 调 vision 模型生成画面摘要，
  写 `.personai/vision-context.json`。主进程经 `VisionWatcherService` 使用
  （默认关闭，在「模型设置 → 屏幕感知」开启）。

## 约定

桌面进程内的 `VisionWatcherService` 默认不使用本地 OCR 降级。
只有在「模型设置 → 屏幕感知 → 允许后台本地 OCR 降级」开启后，视觉模型不可用时
才会尝试本地 OCR；配置字段是 `vision_watcher.ocr_fallback_enabled`，默认 `false`。
详见[性能与资源诊断](../docs/performance-and-diagnostics.md)。

- 数据落点：`.personai/xxx-context.json`（语言无关接口，消费端按新鲜度门读取）。
- 配置来源：`.personai/sidecar-config.json`。
- 单元测试与模块同目录（`test_*.py`），用仓库 venv 运行：
  `venv\Scripts\python.exe -m unittest discover -s sidecar -p "test_*.py"`。
