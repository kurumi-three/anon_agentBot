"""Measure the real wake model with synthetic audio and bundled WAV fixtures.

No microphone, network, or chat model is used. --threads 2 reproduces the old
ORT pool configuration for comparison; omit it to exercise the installed code.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch
import wave

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds', type=int, default=8)
    parser.add_argument('--threads', type=int, choices=(1, 2))
    parser.add_argument('--threshold', type=float, default=.55)
    args = parser.parse_args()
    if not 3 <= args.seconds <= 30:
        parser.error('seconds must be 3..30')
    import numpy as np
    import psutil
    import sherpa_onnx
    from personai import speech_input as speech
    model = speech.resolve_kws_model_dir()
    if model is None:
        parser.error('local wake model is not installed')
    keyword_source = model / 'test_wavs' / 'test_keywords.txt'
    if not keyword_source.is_file():
        keyword_source = model / 'keywords.txt'
    with tempfile.TemporaryDirectory(prefix='personai-wake-bench-') as temporary, patch.dict(os.environ, PERSONAI_DATA_DIR=temporary):
        (Path(temporary) / 'app-config.json').write_text(json.dumps({'speechKwsThreshold': args.threshold}), 'utf-8')
        if keyword_source.is_file():
            keywords = Path(temporary) / 'keywords.txt'
            keywords.write_bytes(keyword_source.read_bytes())
        else:
            keywords = speech.build_kws_keywords_file(['小喵', '悠小喵'], model)
        speech._kws_cache.clear()
        factory = sherpa_onnx.KeywordSpotter
        def create(**kwargs):
            if args.threads is not None:
                kwargs['num_threads'] = args.threads
            return factory(**kwargs)
        with patch.object(sherpa_onnx, 'KeywordSpotter', side_effect=create):
            spotter = speech._load_kws_spotter(model, keywords)
        process = psutil.Process()
        stream = spotter.create_stream()
        silent = np.zeros(3200, dtype=np.float32)
        chunks = 0
        started = time.perf_counter()
        cpu = process.cpu_times()
        while time.perf_counter() - started < args.seconds:
            stream.accept_waveform(16000, silent)
            while spotter.is_ready(stream):
                spotter.decode_stream(stream)
            chunks += 1
            time.sleep(max(0, chunks * .2 - (time.perf_counter() - started)))
        elapsed = time.perf_counter() - started
        current = process.cpu_times()
        result = {'threadsOption': args.threads or 'production', 'threshold': args.threshold, 'seconds': round(elapsed, 2),
                  'cpuPercentOneCore': round(100 * (current.user + current.system - cpu.user - cpu.system) / elapsed, 1),
                  'threads': process.num_threads(), 'rssMB': round(process.memory_info().rss / 1048576, 1)}
        detections = {}
        started = time.perf_counter()
        audio_seconds = 0
        for path in sorted((model / 'test_wavs').glob('*.wav')):
            with wave.open(str(path), 'rb') as wav:
                if wav.getsampwidth() != 2 or wav.getnchannels() != 1 or wav.getframerate() != 16000:
                    continue
                samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype='<i2').astype(np.float32) / 32768
            audio_seconds += len(samples) / 16000
            stream = spotter.create_stream()
            samples = np.concatenate([samples, np.zeros(16000, dtype=np.float32)])
            found = []
            for offset in range(0, len(samples), 3200):
                stream.accept_waveform(16000, samples[offset:offset+3200])
                while spotter.is_ready(stream):
                    spotter.decode_stream(stream)
                    keyword = spotter.get_result(stream)
                    if keyword:
                        found.append(keyword)
                        spotter.reset_stream(stream)
            detections[path.name] = found
        result.update(fixtureAudioSeconds=round(audio_seconds, 2), fixtureDecodeSeconds=round(time.perf_counter() - started, 2), detections=detections)
        print('WAKE_BENCH ' + json.dumps(result, ensure_ascii=True), flush=True)
        speech._kws_cache.clear()
        logging.shutdown()


if __name__ == '__main__':
    main()
