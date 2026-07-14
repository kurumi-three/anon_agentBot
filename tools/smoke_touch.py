# -*- coding: utf-8 -*-
"""冒烟测试:点击部位识别(HitPart→部件名→情绪反应)。

    venv\\Scripts\\python.exe -X utf8 tools\\smoke_touch.py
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
    from personai.live2d_pet import _load_part_names, _TOUCH_RULES

    model_path = get_companion_live2d_path()
    part_names = _load_part_names(model_path)
    assert part_names, "cdi3 部件名没读到"
    print(f"[OK] 读到 {len(part_names)} 个部件名")

    r = Live2DRenderer.instance()
    h = r.load_model(model_path, init_expressions=["水印开关"])
    assert h is not None
    for _ in range(5):
        r.render(h, 300, 585)

    def react(x: float, y: float):
        hits = h.model.HitPart(float(x), float(y), False)
        for pid in hits:
            name = part_names.get(pid, "")
            for keywords, emotion in _TOUCH_RULES:
                if any(k in name for k in keywords):
                    return name, emotion
        return ("/".join(part_names.get(p, p) for p in hits), None)

    # 悠小喵 300×585 画布上的目标点(与 smoke 渲染同尺寸)
    cases = [
        ("头顶", 150, 60, {"开心"}),
        ("脸", 150, 120, {"害羞", "开心"}),  # 可能先命中前发
        ("身体/裙子", 150, 300, {None}),      # 不拦截 → 开关聊天
        ("透明区", 20, 20, {None}),
    ]
    for label, x, y, want in cases:
        name, emo = react(x, y)
        ok = emo in want
        print(f"[{'OK' if ok else 'FAIL'}] 点{label}({x},{y}) 命中'{name}' → {emo}")

    print("DONE")


if __name__ == "__main__":
    main()
