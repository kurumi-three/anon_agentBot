"""本地 sherpa-onnx 中文模型冒烟测试（使用模型自带 WAV，不访问网络）。"""
from __future__ import annotations

import time
import wave
from pathlib import Path

import numpy as np
import sherpa_onnx

ROOT = Path(__file__).resolve().parents[1]
MODEL = (
    ROOT
    / ".personai"
    / "speech-models"
    / "sherpa-onnx-streaming-zipformer-zh-14M-2023-02-23"
)


def main() -> None:
    recognizer = sherpa_onnx.OnlineRecognizer.from_transducer(
        tokens=str(MODEL / "tokens.txt"),
        encoder=str(MODEL / "encoder-epoch-99-avg-1.int8.onnx"),
        decoder=str(MODEL / "decoder-epoch-99-avg-1.int8.onnx"),
        joiner=str(MODEL / "joiner-epoch-99-avg-1.int8.onnx"),
        num_threads=2,
        enable_endpoint_detection=True,
        rule1_min_trailing_silence=1.8,
        rule2_min_trailing_silence=0.8,
        rule3_min_utterance_length=15.0,
    )
    stream = recognizer.create_stream()
    with wave.open(str(MODEL / "test_wavs" / "0.wav"), "rb") as wav:
        sample_rate = wav.getframerate()
        samples = (
            np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
            .astype(np.float32)
            / 32768.0
        )

    started = time.perf_counter()
    for offset in range(0, len(samples), 1600):
        stream.accept_waveform(sample_rate, samples[offset : offset + 1600])
        while recognizer.is_ready(stream):
            recognizer.decode_stream(stream)
    stream.accept_waveform(16_000, np.zeros(16_000, dtype=np.float32))
    while recognizer.is_ready(stream):
        recognizer.decode_stream(stream)
    text = recognizer.get_result(stream)
    assert text, "模型没有识别出文字"
    print(f"[OK] {text}")
    print(f"[OK] 耗时 {time.perf_counter() - started:.2f}s")


if __name__ == "__main__":
    main()
