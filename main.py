"""PersonAI Assistant 入口：默认启动 PySide6 桌面版，`serve` / `web` 子命令启动无头 Web 服务版。"""
import sys

if __name__ == "__main__":
    from multiprocessing import freeze_support

    freeze_support()

    if len(sys.argv) > 1 and sys.argv[1] in {"serve", "web"}:
        from personai.serve import run_headless

        raise SystemExit(run_headless(sys.argv[2:]))

    from personai.app import run

    raise SystemExit(run())
