# -*- coding: utf-8 -*-
"""离屏验证 AddExpression/RemoveExpression 在 14酱 模型上是否真的生效。

对比三帧渲染像素:默认脸 vs AddExpression(组合1 生气) vs Remove 后,
像素有差异 = 表情 API 有效。
"""
import os
import sys
from pathlib import Path

# 注意:不能用 QT_QPA_PLATFORM=offscreen —— offscreen 平台创建不了 QOpenGLContext,
# 用默认 windows 平台;本脚本不开任何窗口,只用渲染器的离屏 surface。
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication

app = QApplication([])

from personai.live2d_render import Live2DRenderer
from personai.config import get_companion_live2d_path

model_path = get_companion_live2d_path()
print("model:", model_path, flush=True)
assert model_path, "companionLive2D 未配置"

r = Live2DRenderer.instance()
h = r.load_model(model_path, init_expressions=["关闭水印"])
assert h is not None, "模型加载失败"
print("loaded, expressions:", flush=True)
try:
    ids = h.model.GetExpressionIds()
    Path(__file__).with_name("_expr_ids.txt").write_text("\n".join(ids), encoding="utf-8")
    print(f"  {len(ids)} expressions (list in tools/_expr_ids.txt)", flush=True)
except Exception as e:
    print("  GetExpressionIds failed:", e, flush=True)


def frame_bytes():
    img = r.render(h, 256, 512)
    assert img is not None and not img.isNull(), "渲染失败"
    return bytes(img.constBits())


base = frame_bytes()

r.set_emotion_expression(h, "组合1 生气")
print("emotion_expr now:", h.emotion_expr, flush=True)
angry = frame_bytes()

r.set_emotion_expression(h, None)
print("emotion_expr cleared:", h.emotion_expr, flush=True)
back = frame_bytes()

diff_angry = sum(1 for a, b in zip(base, angry) if a != b)
diff_back = sum(1 for a, b in zip(base, back) if a != b)
print(f"base vs angry diff bytes: {diff_angry}", flush=True)
print(f"base vs cleared diff bytes: {diff_back}", flush=True)
assert diff_angry > 1000, "AddExpression 没改变画面 → 表情 API 无效!"
print("EXPRESSION API WORKS", flush=True)
