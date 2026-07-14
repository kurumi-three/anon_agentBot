"""采集几秒麦克风底噪并打印 RMS 分布；不保存音频、不访问网络。"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PySide6.QtCore import QTimer
from PySide6.QtMultimedia import QAudioFormat, QAudioSource, QMediaDevices
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from personai.speech_input import _qt_sample_format_name, pcm_rms


def main() -> None:
    app = QApplication(sys.argv)
    device = QMediaDevices.defaultAudioInput()
    requested = QAudioFormat()
    requested.setSampleRate(16_000)
    requested.setChannelCount(1)
    requested.setSampleFormat(QAudioFormat.SampleFormat.Int16)
    fmt = requested if device.isFormatSupported(requested) else device.preferredFormat()
    source = QAudioSource(device, fmt)
    stream = source.start()
    chunks: list[bytes] = []
    levels: list[float] = []

    def read() -> None:
        chunk = bytes(stream.readAll())
        if chunk:
            chunks.append(chunk)
            levels.append(
                pcm_rms(
                    chunk,
                    _qt_sample_format_name(fmt),
                    fmt.channelCount(),
                    fmt.sampleRate(),
                )
            )

    stream.readyRead.connect(read)

    def finish() -> None:
        read()
        source.stop()
        values = np.asarray(levels, dtype=np.float32)
        print("device", device.description())
        print("format", fmt.sampleRate(), fmt.channelCount(), fmt.sampleFormat())
        print("chunks", len(levels), "bytes", sum(len(x) for x in chunks))
        if len(values):
            print(
                "rms",
                {
                    "min": round(float(values.min()), 5),
                    "p50": round(float(np.percentile(values, 50)), 5),
                    "p90": round(float(np.percentile(values, 90)), 5),
                    "p95": round(float(np.percentile(values, 95)), 5),
                    "max": round(float(values.max()), 5),
                },
            )
        app.quit()

    QTimer.singleShot(4000, finish)
    app.exec()


if __name__ == "__main__":
    main()
