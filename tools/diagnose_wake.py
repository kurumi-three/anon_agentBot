"""语音唤醒诊断：一次性定位「要很大声才能唤醒」到底卡在哪。

跑法（在项目根目录）：
    venv\\Scripts\\python.exe tools\\diagnose_wake.py

它会：
1. 列出所有输入设备并标出系统默认的那个（桌宠只听默认设备）
2. 用和桌宠完全相同的格式协商录 6 秒，报告音量 RMS 分布
3. 把这段录音喂给 KWS，在一串阈值上分别试，告诉你需要多低的门槛才认得出

只在本机计算，不保存音频、不上传任何东西。
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtMultimedia import (  # noqa: E402
    QAudioFormat,
    QAudioSource,
    QMediaDevices,
)
from PySide6.QtWidgets import QApplication  # noqa: E402

from personai.config import load_app_config  # noqa: E402
from personai.speech_input import (  # noqa: E402
    VAD_NOISE_FLOOR_PRIOR,
    _kws_model_files,
    _kws_threshold,
    _qt_sample_format_name,
    build_kws_keywords_file,
    pcm_rms,
    pcm_to_mono16,
    resolve_kws_model_dir,
    ungated_onset,
    vad_thresholds,
)

RECORD_SECONDS = 6.0
PROBE_THRESHOLDS = (0.15, 0.20, 0.25, 0.30, 0.35, 0.45, 0.55, 0.65)


def list_devices() -> None:
    default = QMediaDevices.defaultAudioInput()
    print("=" * 68)
    print("输入设备（桌宠只用「系统默认」那一个）")
    print("=" * 68)
    for dev in QMediaDevices.audioInputs():
        mark = "  ← 系统默认，桌宠听的就是它" if dev.id() == default.id() else ""
        print(f"  {dev.description()}{mark}")
    if default.isNull():
        print("  （没有可用麦克风）")


def record(seconds: float) -> tuple[bytes, QAudioFormat]:
    device = QMediaDevices.defaultAudioInput()
    if device.isNull():
        raise RuntimeError("没有可用麦克风")

    requested = QAudioFormat()
    requested.setSampleRate(16_000)
    requested.setChannelCount(1)
    requested.setSampleFormat(QAudioFormat.SampleFormat.Int16)
    fmt = requested if device.isFormatSupported(requested) else device.preferredFormat()

    source = QAudioSource(device, fmt)
    stream = source.start()
    if stream is None:
        raise RuntimeError("无法打开麦克风")

    chunks: list[bytes] = []
    levels: list[float] = []
    name = _qt_sample_format_name(fmt)

    def on_ready() -> None:
        chunk = bytes(stream.readAll())
        if not chunk:
            return
        chunks.append(chunk)
        try:
            levels.append(
                pcm_rms(chunk, name, fmt.channelCount(), fmt.sampleRate())
            )
        except Exception:  # noqa: BLE001
            pass

    stream.readyRead.connect(on_ready)

    app = QApplication.instance() or QApplication([])
    print(f"\n采样格式：{name} | {fmt.sampleRate()} Hz | {fmt.channelCount()} 声道")
    print(f"\n>>> 现在开始录 {seconds:.0f} 秒。请用你**平常说话的音量**说两遍「小喵」。<<<\n")
    for i in range(3, 0, -1):
        print(f"   {i}...")
        time.sleep(1)
    print("   开始说话！")

    QTimer.singleShot(int(seconds * 1000), app.quit)
    app.exec()
    source.stop()

    if levels:
        arr = np.array(levels)
        cfg = load_app_config()
        base = float(cfg.get("speechSilenceThreshold", 0.018))
        onset, release = vad_thresholds(base, VAD_NOISE_FLOOR_PRIOR)
        near_talk = ungated_onset(onset, VAD_NOISE_FLOOR_PRIOR)
        peak = float(arr.max())
        p95 = float(np.percentile(arr, 95))
        print("\n" + "=" * 68)
        print("音量 RMS（0~1）")
        print("=" * 68)
        print(f"  最大   {peak:.4f}")
        print(f"  95分位 {p95:.4f}")
        print(f"  中位   {np.median(arr):.4f}")
        print(f"  最小   {arr.min():.4f}")
        print("\n  参考：说话时峰值正常应在 0.05~0.30；低于 0.02 说明麦克风增益太低。")
        print("\n  ── 对照两道门 ──")
        print(f"  唤醒（KWS）    不看音量，只看下面的识别结果")
        print(f"  续聊近讲门     {near_talk:.4f}  ", end="")
        if p95 >= near_talk:
            print("→ 你的音量过得去，说完可以直接接着说")
        else:
            print("→ **过不去**：这就是「接着说还要再叫一遍唤醒词」的原因")
        print(f"  文本匹配起说门 {onset:.4f}（没有 KWS 模型时才走这条）")
    return b"".join(chunks), fmt


def probe_kws(raw: bytes, fmt: QAudioFormat) -> None:
    model_dir = resolve_kws_model_dir()
    print("\n" + "=" * 68)
    print("KWS 唤醒词识别")
    print("=" * 68)
    if model_dir is None:
        print("  没装 KWS 模型 → 唤醒走『录音+转写+文本匹配』，那条路才看音量。")
        return

    cfg = load_app_config()
    words = cfg.get("speechWakeWords") or ["小喵"]
    keywords = build_kws_keywords_file([str(w) for w in words], model_dir)
    if keywords is None:
        print("  唤醒词编不出关键词文件。")
        return

    files = _kws_model_files(model_dir)
    if files is None:
        print(f"  模型文件不完整：{model_dir}")
        return

    pcm = pcm_to_mono16(
        raw, _qt_sample_format_name(fmt), fmt.channelCount(), fmt.sampleRate()
    )
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
    if samples.size == 0:
        print("  没录到音频。")
        return

    import sherpa_onnx

    current = _kws_threshold()
    print(f"  当前配置阈值 = {current}（sherpa-onnx 库默认 0.25）")
    print(f"  唤醒词 = {words}\n")

    for threshold in PROBE_THRESHOLDS:
        spotter = sherpa_onnx.KeywordSpotter(
            tokens=str(model_dir / "tokens.txt"),
            encoder=str(files[0]),
            decoder=str(files[1]),
            joiner=str(files[2]),
            keywords_file=str(keywords),
            num_threads=2,
            keywords_threshold=threshold,
        )
        stream = spotter.create_stream()
        stream.accept_waveform(16_000, samples)
        hits: list[str] = []
        while spotter.is_ready(stream):
            spotter.decode_stream(stream)
            result = spotter.get_result(stream)
            if result:
                hits.append(result.strip())
                spotter.reset_stream(stream)
        star = " ←当前设置" if abs(threshold - current) < 1e-6 else ""
        status = f"命中 {hits}" if hits else "没认出来"
        print(f"  阈值 {threshold:.2f}：{status}{star}")

    print(
        "\n  怎么读：找到「刚好能命中」的那个阈值，写进设置页比它再低一档即可。\n"
        "  如果所有阈值都没命中，问题在麦克风增益或设备选错，不在阈值。"
    )


def main() -> int:
    seconds = RECORD_SECONDS
    for i, arg in enumerate(sys.argv[1:]):
        if arg == "--seconds" and i + 2 <= len(sys.argv[1:]):
            try:
                seconds = max(3.0, min(float(sys.argv[i + 2]), 120.0))
            except (TypeError, ValueError):
                pass
    # QMediaDevices 必须在 QCoreApplication 之后用,否则枚举设备会报警告
    QApplication.instance() or QApplication([])
    list_devices()
    try:
        raw, fmt = record(seconds)
    except Exception as exc:  # noqa: BLE001
        print(f"\n录音失败：{type(exc).__name__}: {exc}")
        return 1
    probe_kws(raw, fmt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
