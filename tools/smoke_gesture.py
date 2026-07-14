# -*- coding: utf-8 -*-
"""冒烟测试:参数手势(gesture.py)真的让画面动起来。

    venv\\Scripts\\python.exe -X utf8 tools\\smoke_gesture.py
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv)  # noqa: F841
    from personai.config import get_companion_live2d_path
    from personai.live2d_render import Live2DRenderer
    from personai.gesture import GestureEngine, _GESTURES, _EMOTION_GESTURE

    # 1) 纯计算:每个手势的波形起止归零(不会跳变)、中段有输出
    for name, (dur, waves) in _GESTURES.items():
        for pid, w in waves.items():
            assert abs(w(0.0)) < 0.5 and abs(w(1.0)) < 0.5, f"{name}.{pid} 起止未归零"
        peak = max(abs(w(t / 20)) for w in waves.values() for t in range(21))
        assert peak > 1.0, f"{name} 全程几乎没动"
    print(f"[OK] {len(_GESTURES)} 个手势波形起止归零、中段有效")
    assert set(_EMOTION_GESTURE) == {
        "开心", "生气", "喜欢", "害羞", "难过", "惊讶", "无奈", "得意", "疲惫", "调皮", "平静",
    }, "情绪表未覆盖 11 词"
    print("[OK] 11 种情绪都有手势")

    # 2) 渲染:手势播放中画面逐帧变化(与 GL 叠加链路联动)
    r = Live2DRenderer.instance()
    h = r.load_model(get_companion_live2d_path(), init_expressions=["水印开关"])
    assert h is not None
    h.model.StopAllMotions()
    h.model.SetAutoBreathEnable(False)
    h.model.SetAutoBlinkEnable(False)
    for _ in range(8):
        r.render(h, 300, 585)

    eng = GestureEngine()
    eng.idle_enabled = False

    def frame() -> bytes:
        img = r.render(h, 300, 585)
        # 差异比较只需要确认画面在动。缩到 1/4 后再逐字节比较，
        # 避免每帧在 Python 中扫描约 70 万字节。
        preview = img.scaled(
            75,
            146,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )
        return bytes(preview.constBits())

    def diff(a: bytes, b: bytes) -> int:
        return sum(x != y for x, y in zip(a, b))

    # 等物理(头发)衰减稳定。按墙钟时间设上限：单帧 GL 渲染并非零耗时，
    # 用固定 400 帧会把原本的“12 秒”放大到一分钟以上。
    still_a = frame()
    stable_runs = 0
    baseline_deadline = time.monotonic() + 12.0
    while time.monotonic() < baseline_deadline:
        time.sleep(0.02)
        cur = frame()
        if diff(still_a, cur) < 40:
            stable_runs += 1
            if stable_runs >= 2:
                still_a = cur
                break
        else:
            stable_runs = 0
        still_a = cur
    else:
        raise AssertionError("12 秒内物理未静止")
    noise = diff(frame(), still_a)
    print(f"[OK] 基线稳定(缩略图残余噪声 {noise} 字节)")

    eng.play("nod")
    changed = 0
    frames = 0
    peak_diff = 0
    change_threshold = max(120, noise * 10)
    gesture_deadline = time.monotonic() + 1.4
    while time.monotonic() < gesture_deadline:
        time.sleep(0.02)
        h.param_offsets = eng.sample()
        score = diff(frame(), still_a)
        frames += 1
        peak_diff = max(peak_diff, score)
        if score > change_threshold:
            changed += 1
    required = max(3, frames // 2)
    assert changed >= required, (
        f"nod 手势仅 {changed}/{frames} 帧明显变化"
        f"(要求 {required}, 峰值 {peak_diff}, 阈值 {change_threshold})"
    )
    print(f"[OK] nod 手势 {frames} 帧里 {changed} 帧明显变化(峰值 {peak_diff})")

    # 3) 手势结束后回到基线附近(加法偏移不留残余;物理需要几秒回摆)
    h.param_offsets = {}
    end = still_a
    recovery_deadline = time.monotonic() + 6.0
    while time.monotonic() < recovery_deadline:
        time.sleep(0.02)
        end = frame()
        if diff(end, still_a) < change_threshold:
            break
    residual = diff(end, still_a)
    # 缩略图共约 4.4 万字节；7500 与旧版全尺寸 12 万阈值比例近似。
    assert residual < 7_500, f"手势结束后残差仍过大: {residual}"
    print(f"[OK] 手势结束画面回到基线附近(残差 {residual})")
    r.dispose()
    app.quit()
    print("DONE")


if __name__ == "__main__":
    main()
