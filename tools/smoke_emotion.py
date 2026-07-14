# -*- coding: utf-8 -*-
"""情绪链路冒烟:解析器纯函数 + ChatPanel 流式剥离(离屏)。

运行: venv/Scripts/python.exe tools/smoke_emotion.py
"""
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from personai import emotion  # noqa: E402

# —— 1. 解析器 ——
cases = [
    ("[开心]今天不错!", ("开心", "今天不错!")),
    ("【害羞】别这样说啦", ("害羞", "别这样说啦")),
    (" [生气] 哼!", ("生气", "哼!")),
    ("[不存在词]正文", (None, "正文")),          # 未知词:剥掉但不触发
    ("没有标记的普通回复", (None, "没有标记的普通回复")),
    ("[平静]好的。", ("平静", "好的。")),
    ("", (None, "")),
    ("[开心", (None, "[开心")),                   # 未闭合:原样保留
]
for text, want in cases:
    got = emotion.parse_leading_emotion(text)
    assert got == want, f"parse({text!r}) = {got}, want {want}"
print("parser: 8/8 OK")

# —— 2. 词表都映射到真实存在的表情(模型在则查,不在则跳过) ——
import json  # noqa: E402

from personai.config import get_companion_live2d_path  # noqa: E402

_configured = get_companion_live2d_path()
model_json = Path(_configured) if _configured else Path("__missing__")
if model_json.is_file():
    d = json.loads(model_json.read_text(encoding="utf-8"))
    real = {e["Name"] for e in d["FileReferences"]["Expressions"]}
    for emo in emotion.EMOTIONS:
        expr = emotion.expression_for(emo)
        assert expr is None or expr in real, f"{emo} -> {expr} 不在模型表情里"
    print("mapping: 全部命中模型表情 OK")
else:
    print("mapping: 模型文件不在,跳过")

# —— 3. ChatPanel 流式剥离(离屏) ——
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication([])
from personai.chat_panel import ChatPanel  # noqa: E402

panel = ChatPanel()
panel.set_emotion_enabled(True)
emitted = []
panel.emotion_detected.connect(emitted.append)

panel._emo_pending = True
panel._emo_buf = ""
panel._cur_text = ""
panel._cur_bubble = panel._add_bubble("▍", "assistant")

# 标记拆成两个 delta 到达
panel._append_delta("[开")
assert panel._cur_text == "", "半截标记不该上屏"
panel._append_delta("心]你好")
assert emitted == ["开心"], f"emitted={emitted}"
assert panel._cur_text == "你好", f"cur_text={panel._cur_text!r}"
panel._append_delta("呀")
assert panel._cur_text == "你好呀"
print("streaming strip: OK")

# 无标记回复:缓冲攒够后原样放行
panel2 = ChatPanel()
panel2.set_emotion_enabled(True)
emitted2 = []
panel2.emotion_detected.connect(emitted2.append)
panel2._emo_pending = True
panel2._cur_text = ""
panel2._cur_bubble = panel2._add_bubble("▍", "assistant")
panel2._append_delta("这是一条完全没有情绪标记的很长很长很长很长的回复内容啊,超过缓冲阈值了")
assert emitted2 == [], f"emitted2={emitted2}"
assert panel2._cur_text.startswith("这是一条"), panel2._cur_text
print("no-tag passthrough: OK")

# _on_done 兜底:整条含标记(短回复没触发流式判定)
panel3 = ChatPanel()
panel3.set_emotion_enabled(True)
emitted3 = []
panel3.emotion_detected.connect(emitted3.append)
panel3._emo_pending = True
panel3._cur_bubble = panel3._add_bubble("▍", "assistant")
panel3._on_done("[得意]搞定", False)
assert emitted3 == ["得意"], f"emitted3={emitted3}"
assert panel3._messages[-1]["content"] == "搞定", panel3._messages[-1]
print("_on_done fallback: OK")

print("ALL PASS")
