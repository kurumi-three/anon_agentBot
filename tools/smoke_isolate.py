# -*- coding: utf-8 -*-
"""定性测试:把呼吸/眨眼/待机动作全冻死,再单独测眼神跟随、表情是否真生效。

之前的测试都在模型持续动画(呼吸+眨眼+动作+物理)下测"帧差",量到的是环境噪声,
不是被测功能本身。这里先冻结一切,再只改一个变量,差异才有意义。

    venv\\Scripts\\python.exe -X utf8 tools\\smoke_isolate.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> None:
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv)  # noqa: F841
    from personai.config import get_companion_live2d_path
    from personai.live2d_render import Live2DRenderer
    from personai import emotion as emotion_map

    model_path = get_companion_live2d_path()
    r = Live2DRenderer.instance()
    h = r.load_model(model_path, init_expressions=["水印开关"])
    assert h is not None

    m = h.model
    W, HH = 300, 585

    def frame() -> bytes:
        img = r.render(h, W, HH)
        return bytes(img.constBits())

    def diff(a: bytes, b: bytes) -> int:
        return sum(x != y for x, y in zip(a, b))

    # —— 冻结一切环境动画 ——
    m.StopAllMotions()
    for meth, arg in (
        ("SetAutoBreathEnable", False),
        ("SetAutoBlinkEnable", False),
    ):
        fn = getattr(m, meth, None)
        if fn:
            fn(arg)
    # 物理会持续衰减,多跑几十帧等它稳定
    for _ in range(60):
        r.drag(h, 0.0, 0.0)
        frame()

    # 冻结验证:连续两帧应几乎一致
    a = frame()
    b = frame()
    print(f"[冻结] 连续两帧差异 {diff(a, b)}  (应 < 2000,否则动画没冻住)")

    # —— 测 1:眼神跟随(只改 drag,别的不动)——
    r.drag(h, -1.0, -1.0)   # 看左下
    for _ in range(20):     # drag 有阻尼,跑够帧让它到位
        r.drag(h, -1.0, -1.0)
        frame()
    look_ll = frame()

    r.drag(h, 1.0, 1.0)     # 看右上
    for _ in range(20):
        r.drag(h, 1.0, 1.0)
        frame()
    look_ur = frame()
    d_eye = diff(look_ll, look_ur)
    print(f"[眼神] 看左下 vs 看右上 差异 {d_eye}  {'OK 跟随生效' if d_eye > 8000 else 'FAIL 眼神纹丝不动'}")

    # —— 测 2:表情(drag 固定,只加/去表情)——
    r.drag(h, 0.0, 0.0)
    for _ in range(20):
        r.drag(h, 0.0, 0.0)
        frame()
    base = frame()

    expr = emotion_map.expression_for("开心")
    r.set_emotion_expression(h, expr)
    for _ in range(20):     # 表情淡入也要时间
        r.drag(h, 0.0, 0.0)
        frame()
    with_expr = frame()
    d_expr = diff(base, with_expr)
    print(f"[表情] {expr} 加表情前后差异 {d_expr}  {'OK 表情生效' if d_expr > 8000 else 'FAIL 表情没出来'}")

    print("DONE")


if __name__ == "__main__":
    main()
