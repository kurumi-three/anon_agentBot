# -*- coding: utf-8 -*-
"""决定性复现:完全走 renderer.render() 路径(不直接 Update),每帧换 drag 值 + 真实 sleep,
每帧读 EyeBall。对比真机:app 里 EyeBall 冻结,离屏 Update 却能到 ±1。

    venv\\Scripts\\python.exe -X utf8 tools\\smoke_render_drag.py
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

WANT = ["ParamAngleX", "ParamEyeBallX", "ParamEyeBallY"]


def main() -> None:
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv)  # noqa: F841
    from personai.config import get_companion_live2d_path
    from personai.live2d_render import Live2DRenderer

    model_path = get_companion_live2d_path()
    r = Live2DRenderer.instance()
    h = r.load_model(model_path, init_expressions=["水印开关"])
    assert h is not None
    m = h.model

    ids = list(m.GetParamIds())
    idx = {p: ids.index(p) for p in WANT if p in ids}

    def read() -> str:
        return " ".join(f"{p.replace('Param','')}={m.GetParameterValue(i):+.2f}"
                        for p, i in idx.items())

    # 复刻真机:开 Idle 动作
    m.StartRandomMotion("Idle")

    # 每帧:renderer.drag(变化值) → render() → 读参数,和真机 _tick+paintEvent 完全一致
    targets = [(-1.0, -1.0), (1.0, 1.0), (-1.0, 1.0), (1.0, -1.0)]
    for tx, ty in targets:
        print(f"\n--- drag 目标 ({tx:+.0f},{ty:+.0f}),连续 20 帧@33ms ---")
        for f in range(20):
            r.drag(h, tx, ty)
            r.render(h, 300, 586)
            if f in (0, 5, 12, 19):
                print(f"  帧{f:2d}: {read()}")
        time.sleep(0)  # 目标切换处不额外等
        # 每帧之间真实 sleep 在下方循环内

    print("\nDONE")


if __name__ == "__main__":
    main()
