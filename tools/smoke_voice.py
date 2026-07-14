# -*- coding: utf-8 -*-
"""冒烟测试:edge-tts 合成 → QMediaPlayer 播放 → 口型包络。

需要联网(edge-tts 是微软在线接口)、需要声卡。默认平台运行:
    venv\\Scripts\\python.exe -X utf8 tools\\smoke_voice.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> None:
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv)

    from personai.voice import VoicePlayer, tts_text

    # 1) 文本清洗
    raw = "你好呀![链接](https://example.com) `code` \n```py\nprint(1)\n```\n**加粗**结束。"
    cleaned = tts_text(raw)
    assert "http" not in cleaned and "```" not in cleaned and "print" not in cleaned, cleaned
    assert "(" not in cleaned.replace("(代码略)", ""), cleaned  # markdown 链接只留文字
    print(f"[OK] tts_text 清洗: {cleaned!r}")

    # 2) 合成+播放+口型
    vp = VoicePlayer()
    levels: list[float] = []
    vp.mouth_level.connect(levels.append)

    state = {"started": False, "finished": False}
    vp.started.connect(lambda: state.__setitem__("started", True))

    def on_fin() -> None:
        state["finished"] = True
        nonzero = [x for x in levels if x > 0.05]
        print(f"[{'OK' if state['started'] else 'FAIL'}] 播放已开始")
        print(
            f"[{'OK' if len(nonzero) >= 5 else 'FAIL'}] 口型包络输出 "
            f"{len(levels)} 帧,其中张嘴帧 {len(nonzero)},峰值 {max(levels, default=0):.2f}"
        )
        print("DONE")
        app.quit()

    vp.finished.connect(on_fin)
    vp.speak("你好呀,我是悠小喵,很高兴见到你!")

    # 25 秒兜底退出(网络失败时)
    def bail() -> None:
        if not state["finished"]:
            print("[FAIL] 25 秒内未完成(网络问题或合成失败,看上方日志)")
            app.quit()

    QTimer.singleShot(25_000, bail)
    app.exec()


if __name__ == "__main__":
    main()
