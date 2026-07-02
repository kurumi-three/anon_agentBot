# personAi Assistant - Python Sidecar

负责一切"模型/感知/数据"密集型任务的 Python 模块集合：截图视觉感知、代码变更
监听等。

> 历史背景：早期是 TS（Electron）主进程 + 独立 Python 子进程，靠 `.personai/*.json`
> 文件桥交换数据。现在主进程本身就是 Python，这些模块直接被 `personai/services/`
> 下的进程内服务**当库导入**（见 `code_watcher_service.py`、`vision_watcher_service.py`），
> 不再 spawn 子进程。下面的「独立运行」入口保留，仅用于单独调试。

## 现有 sidecar

- `code_watcher/` — 监听活跃项目的文件改动，写 `.personai/code-context.json`。
  主进程经 `CodeWatcherService` 进程内使用；独立调试：`python -m sidecar.code_watcher`。
- `vision_watcher/` — 定时截图 + vision 模型生成画面摘要，写
  `.personai/vision-context.json`。主进程经 `VisionWatcherService` 进程内使用
  （默认关闭，在「模型设置 → 屏幕感知」开启）；独立调试：`python -m sidecar.vision_watcher`。

## 约定

- 数据落点：`.personai/xxx-context.json`（语言无关接口，消费端按新鲜度门读取）。
- 配置来源：`.personai/sidecar-config.json`。
- 每个 sidecar 可独立运行调试：`python -m sidecar.xxx`。
