# -*- coding: utf-8 -*-
"""冒烟测试:当前配置的桌宠模型(app-config.json companionLive2D)的动作 + 表情是否生效。

必须在默认平台运行(offscreen 无法创建 QOpenGLContext):
    venv\\Scripts\\python.exe -X utf8 tools\\smoke_haru_motion.py
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def frame_bytes(renderer, handle) -> bytes:
    img = renderer.render(handle, 300, 300)
    assert img is not None and not img.isNull(), "渲染失败"
    from PySide6.QtCore import QBuffer

    buf = QBuffer()
    buf.open(QBuffer.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


def main() -> None:
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv)  # noqa: F841
    from personai.config import get_companion_live2d_path
    from personai.live2d_render import Live2DRenderer
    from personai import emotion

    model_path = sys.argv[1] if len(sys.argv) > 1 else get_companion_live2d_path()
    assert model_path, "未配置 companionLive2D"
    print(f"模型: {model_path}")

    renderer = Live2DRenderer.instance()
    handle = renderer.load_model(model_path, init_expressions=["关闭水印", "水印开关"])
    assert handle is not None, "模型加载失败"
    print(f"[OK] 加载成功 canvas={handle.canvas_w}x{handle.canvas_h}")

    for _ in range(5):
        base = frame_bytes(renderer, handle)

    # 1) 动作:Idle 组应改变画面
    handle.model.StartRandomMotion("Idle")
    changed = 0
    prev = base
    for _ in range(30):
        time.sleep(0.033)
        cur = frame_bytes(renderer, handle)
        if cur != prev:
            changed += 1
        prev = cur
    print(f"[{'OK' if changed >= 5 else 'FAIL'}] Idle 动作播放中 30 帧里 {changed} 帧发生变化")

    # 2) 情绪链:每种情绪映射到的表情逐个应用,画面应变化
    for emo in ["开心", "生气", "害羞", "无奈", "调皮"]:
        expr = emotion.expression_for(emo)
        before = frame_bytes(renderer, handle)
        renderer.set_emotion_expression(handle, expr)
        time.sleep(0.3)
        for _ in range(5):
            after = frame_bytes(renderer, handle)
            time.sleep(0.033)
        diff = sum(a != b for a, b in zip(before, after)) + abs(len(before) - len(after))
        print(f"[{'OK' if diff > 100 else 'FAIL'}] {emo} → {expr} 像素差异≈{diff}")
        renderer.set_emotion_expression(handle, None)
        time.sleep(0.2)

    print("DONE")


if __name__ == "__main__":
    main()
