"""Measure the configured Live2D model alone, without audio/network services.

Uses temporary app data. Shows a small pet window for warmup + measurement.
CPU follows psutil's convention: 100% means one logical CPU core.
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

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.dont_write_bytecode = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', default='', help='model3.json; defaults to the configured pet')
    parser.add_argument('--seconds', type=int, default=8)
    parser.add_argument('--size', type=int, default=240)
    args = parser.parse_args()
    if not 3 <= args.seconds <= 60 or not 80 <= args.size <= 800:
        parser.error('seconds must be 3..60 and size must be 80..800')
    from personai.config import load_app_config
    model = args.model or load_app_config().get('companionLive2D', '')
    if not model or not Path(model).is_file():
        parser.error('configure a Live2D pet or specify --model')

    temporary = tempfile.TemporaryDirectory(prefix='personai-render-bench-')
    os.environ['PERSONAI_DATA_DIR'] = temporary.name
    os.environ['PERSONAI_DECISION_ENABLED'] = '0'
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    import psutil
    from personai.desktop.live2d_pet import Live2DPet

    app = QApplication([])
    pet = Live2DPet(str(model), args.size, lambda *a: None)
    pet.show()
    process = psutil.Process()
    state = {}

    def begin():
        state.update(cpu=process.cpu_times(), at=time.perf_counter(), frames=pet._frames)
        QTimer.singleShot(args.seconds * 1000, finish)

    def finish():
        cpu = process.cpu_times()
        elapsed = time.perf_counter() - state['at']
        frames = pet._frames - state['frames']
        valid = pet.loaded and frames > 0
        print('RENDER_BENCH ' + json.dumps({
            'ok': valid, 'seconds': round(elapsed, 2), 'frames': frames,
            'cpuPercentOneCore': round(100 * (cpu.user + cpu.system - state['cpu'].user - state['cpu'].system) / elapsed, 1),
            'rssMB': round(process.memory_info().rss / 1048576, 1),
            'threads': process.num_threads(),
        }), flush=True)
        pet.hide()
        app.exit(0 if valid else 1)

    QTimer.singleShot(2000, begin)
    code = app.exec()
    logging.shutdown()
    temporary.cleanup()
    return code


if __name__ == '__main__':
    sys.exit(main())
