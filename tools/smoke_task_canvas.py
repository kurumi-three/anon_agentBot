"""真实 QWebEngine 桌宠空间冒烟。

加载打包后的 ui/dist，通过 QWebChannel 连接 Python Bridge，检查关键 DOM
语义并保存截图。脚本使用 os._exit 结束，避免 Windows 上 WebEngine 子进程
析构拖住命令行冒烟。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault(
    "QTWEBENGINE_CHROMIUM_FLAGS",
    "--no-sandbox --disable-gpu-sandbox --use-angle=swiftshader "
    "--enable-unsafe-swiftshader",
)
os.environ.setdefault("QTWEBENGINE_DISABLE_SANDBOX", "1")
os.environ.setdefault("QT_OPENGL", "software")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--screenshot",
        default=str(ROOT / "ui" / "task-canvas-smoke.png"),
    )
    parser.add_argument("--progress", default="")
    parser.add_argument("--timeout", type=float, default=20.0)
    return parser.parse_args()


def main() -> None:
    args = _arguments()
    screenshot = Path(args.screenshot).resolve()
    screenshot.parent.mkdir(parents=True, exist_ok=True)
    progress = Path(args.progress).resolve() if args.progress else screenshot.with_suffix(".log")
    progress.parent.mkdir(parents=True, exist_ok=True)
    progress.write_text("", encoding="utf-8")

    def mark(value: str) -> None:
        with progress.open("a", encoding="utf-8") as stream:
            stream.write(value + "\n")

    mark("arguments")
    data_dir = tempfile.TemporaryDirectory(prefix="personai-space-smoke-")
    os.environ["PERSONAI_DATA_DIR"] = data_dir.name
    mark("temporary-data")
    state = {"attempts": 0, "finished": False}

    def watchdog() -> None:
        threading.Event().wait(max(1.0, args.timeout))
        if state["finished"]:
            return
        state["finished"] = True
        print(
            "SPACE_SMOKE="
            + json.dumps(
                {
                    "ok": False,
                    "code": 4,
                    "dom": {"error": "timeout"},
                    "screenshot": str(screenshot),
                    "screenshotSaved": False,
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        os._exit(4)

    threading.Thread(target=watchdog, daemon=True).start()
    mark("watchdog-started")

    QApplication.setAttribute(
        Qt.ApplicationAttribute.AA_ShareOpenGLContexts,
        True,
    )
    QApplication.setAttribute(
        Qt.ApplicationAttribute.AA_UseSoftwareOpenGL,
        True,
    )
    mark("import-window")
    from personai.task_canvas_window import TaskCanvasWindow

    mark("window-imported")
    app = QApplication(sys.argv)
    mark("app-created")
    window = TaskCanvasWindow(None)
    mark("window-created")
    window.view.loadStarted.connect(lambda: mark("load-started"))
    window.view.loadProgress.connect(lambda value: mark(f"load-progress:{value}"))
    window.view.loadFinished.connect(lambda ok: mark(f"load-finished:{ok}"))
    window.view.page().renderProcessTerminated.connect(
        lambda status, code: mark(f"render-terminated:{status}:{code}")
    )
    window.show()
    mark("window-shown")

    def finish(code: int, payload: object) -> None:
        if state["finished"]:
            return
        state["finished"] = True
        saved = False
        if code == 0:
            saved = window.grab().save(str(screenshot))
        output = {
            "ok": code == 0,
            "code": code,
            "dom": payload,
            "screenshot": str(screenshot),
            "screenshotSaved": saved,
        }
        print(
            "SPACE_SMOKE=" + json.dumps(output, ensure_ascii=False),
            flush=True,
        )
        try:
            window._teardown_web()
        except Exception:  # noqa: BLE001
            pass
        data_dir.cleanup()
        os._exit(code)

    def poll() -> None:
        state["attempts"] += 1
        expression = """
        (() => {
          const text = document.body?.innerText || '';
          return {
            ready: Boolean(document.querySelector('.app-shell')),
            brand: document.querySelector('.brand')?.textContent?.trim() || '',
            subtitle: document.querySelector('.brand-sub')?.textContent?.trim() || '',
            summary: document.querySelector('.summary')?.textContent?.trim() || '',
            hasAbilityHelper: text.includes('能力帮手'),
            hasPrivateChat: text.includes('私聊'),
            hasCoordinatorPersona: text.includes('协调器'),
            bodyLength: text.length,
            href: location.href
          };
        })()
        """

        def received(value: object) -> None:
            if isinstance(value, dict) and value.get("ready"):
                valid = (
                    value.get("brand") == "桌宠空间"
                    and "一位主桌宠" in str(value.get("subtitle") or "")
                    and bool(value.get("hasAbilityHelper"))
                    and not bool(value.get("hasPrivateChat"))
                    and not bool(value.get("hasCoordinatorPersona"))
                    and int(value.get("bodyLength") or 0) > 20
                )
                finish(0 if valid else 2, value)
                return
            if state["attempts"] >= 50:
                finish(3, value)
                return
            QTimer.singleShot(250, poll)

        window.view.page().runJavaScript(expression, received)

    QTimer.singleShot(300, poll)
    app.exec()
    finish(5, {"error": "event_loop_exited"})


if __name__ == "__main__":
    main()
