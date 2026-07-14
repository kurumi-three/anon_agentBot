# -*- coding: utf-8 -*-
"""端到端:建真正的 Live2DPet 控件,显示出来,触发情绪/点击,抓控件实际画出的像素。
之前的测试全绕过了控件层(只测 renderer),这个测控件的 paintEvent/_tick/_touch_react 全链路。

    venv\\Scripts\\python.exe -X utf8 tools\\smoke_pet_widget.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> None:
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import QPoint

    app = QApplication(sys.argv)
    from personai.config import get_companion_live2d_path
    from personai.live2d_pet import Live2DPet

    model_path = get_companion_live2d_path()
    print(f"model_path = {model_path}")

    events: list[str] = []

    pet = Live2DPet(
        model_path,
        240,
        on_drag_window=lambda *a: events.append("drag"),
        on_click=lambda: events.append("click"),
        on_context_menu=lambda *a: None,
    )
    print(f"loaded = {pet.loaded}, size = {pet.width()}x{pet.height()}")
    pet.show()

    def pump(n: int = 12) -> None:
        for _ in range(n):
            app.processEvents()

    def grab_bytes() -> bytes:
        # grab() 抓的是控件真正合成到屏幕的内容(走 paintEvent)
        img = pet.grab().toImage()
        return bytes(img.constBits()), img.width() * img.height()

    def diff(a, b) -> int:
        return sum(x != y for x, y in zip(a, b))

    pump(20)
    base, npx = grab_bytes()
    nonzero = sum(1 for i in range(3, len(base), 4) if base[i] != 0)  # alpha≠0 的像素
    print(f"控件 grab: {npx} 像素, 其中不透明 {nonzero}")
    if nonzero < 100:
        print("FAIL: 控件根本没画出模型(grab 全透明)—— paintEvent 没把 QImage 画上去")
        return

    # —— 触发情绪表情 ——
    pet.set_emotion("开心")
    pump(20)
    after_emo, _ = grab_bytes()
    d_emo = diff(base, after_emo)
    print(f"set_emotion('开心') 后与基线差异: {d_emo}")

    # —— 模拟点击脸(捏脸→害羞)——
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtCore import QEvent, QPointF, Qt

    def click_at(x: int, y: int) -> None:
        pos = QPointF(x, y)
        gpos = pet.mapToGlobal(QPoint(x, y))
        press = QMouseEvent(QEvent.Type.MouseButtonPress, pos, QPointF(gpos),
                            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        rel = QMouseEvent(QEvent.Type.MouseButtonRelease, pos, QPointF(gpos),
                          Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
        app.sendEvent(pet, press)
        app.sendEvent(pet, rel)

    events.clear()
    pet._clear_emotion()
    pump(15)
    base2, _ = grab_bytes()
    # 脸大概在窗口中上部
    click_at(pet.width() // 2, int(pet.height() * 0.22))
    pump(20)
    after_click, _ = grab_bytes()
    d_click = diff(base2, after_click)
    print(f"点脸后与基线差异: {d_click}, 事件: {events}")

    ok = d_emo > 5000 and nonzero > 100
    print("DONE" if ok else "FAIL: 情绪表情在控件层没体现")


if __name__ == "__main__":
    main()
