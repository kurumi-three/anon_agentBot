"""Live2D 模型独立验证脚本（与桌宠集成解耦）。

用法：
    venv/Scripts/python.exe tools/live2d_smoke.py --model "D:/path/to/xxx.model3.json"

在一个普通（不透明、有边框）的 QOpenGLWidget 窗口里直接渲染指定 Live2D 模型。
若这里能正常显示而桌宠里不行，问题在集成/透明合成；若这里就报错，问题在模型或 GL 环境。
便于把「模型能不能加载渲染」与「桌宠窗合成」两件事分开排查。
"""
from __future__ import annotations

import argparse
import sys

from PySide6.QtCore import QTimer
from PySide6.QtGui import QSurfaceFormat
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import QApplication


class Live2DGLWidget(QOpenGLWidget):
    """最朴素的 Live2D 渲染：直接在自己的 GL 上下文里 init/load/draw。"""

    def __init__(self, model_path: str) -> None:
        super().__init__()
        self._model_path = model_path
        self._model = None
        self._l2d = None
        timer = QTimer(self)
        timer.setInterval(16)  # ~60fps
        timer.timeout.connect(self.update)
        timer.start()

    def initializeGL(self) -> None:
        import live2d.v3 as live2d

        self._l2d = live2d
        live2d.init()
        live2d.glInit()
        self._model = live2d.LAppModel()
        self._model.LoadModelJson(self._model_path)
        self._model.SetAutoBlinkEnable(True)
        self._model.SetAutoBreathEnable(True)
        print(f"[smoke] 已加载模型：{self._model_path}", flush=True)
        try:
            print("[smoke] motion groups:", self._model.GetMotionGroups(), flush=True)
        except Exception as e:  # noqa: BLE001
            print("[smoke] GetMotionGroups 失败：", e, flush=True)

    def resizeGL(self, w: int, h: int) -> None:
        if self._model is not None:
            self._model.Resize(w, h)

    def paintGL(self) -> None:
        if self._model is None or self._l2d is None:
            return
        self._l2d.clearBuffer(0.1, 0.1, 0.12, 1.0)  # 深灰底，方便看清模型轮廓
        self._model.Update()
        self._model.Draw()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._model is not None:
            pos = event.position()
            self._model.Drag(pos.x(), pos.y())


def main() -> int:
    parser = argparse.ArgumentParser(description="Live2D 模型独立验证")
    parser.add_argument("--model", required=True, help="路径：xxx.model3.json")
    args = parser.parse_args()

    fmt = QSurfaceFormat()
    fmt.setAlphaBufferSize(8)
    fmt.setDepthBufferSize(24)
    fmt.setStencilBufferSize(8)
    QSurfaceFormat.setDefaultFormat(fmt)

    app = QApplication(sys.argv)
    w = Live2DGLWidget(args.model)
    w.setMouseTracking(True)
    w.resize(400, 520)
    w.setWindowTitle("Live2D smoke test")
    w.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
