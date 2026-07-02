"""Code watcher entry point.

Monitors project directories for file changes using watchdog,
periodically writes a JSON snapshot to .personai/code-context.json.

Usage:
    python -m sidecar.code_watcher
"""

import signal
import sys
import time
from pathlib import Path

from watchdog.observers import Observer

from .config import get_code_watcher_config, get_personai_dir
from .watcher import CodeChangeHandler
from .summary import write_snapshot


def infer_active_file() -> str | None:
    """Try to read active window title from .personai/active-context.json."""
    try:
        import json
        active_path = get_personai_dir() / "active-context.json"
        raw = active_path.read_text("utf-8")
        data = json.loads(raw)
        window_title = data.get("window", "")
        # Typical: "aggregator.ts - Code" or "main.py - Rider"
        # Extract the file name part (before the " - IDE" suffix)
        for separator in [" - ", " — "]:
            if separator in window_title:
                candidate = window_title.split(separator)[0].strip()
                if "." in candidate:  # looks like a filename
                    return candidate
        return None
    except Exception:
        return None


def main() -> None:
    config = get_code_watcher_config()

    if not config.get("enabled", True):
        print("[code_watcher] disabled in config, exiting")
        return

    watch_dirs = config.get("watch_dirs", [str(Path.cwd())])
    ignore_patterns = config.get("ignore_patterns", [])
    interval_ms = config.get("snapshot_interval_ms", 5000)
    interval_s = interval_ms / 1000

    observer = Observer()
    handlers: list[CodeChangeHandler] = []

    for watch_dir in watch_dirs:
        watch_path = Path(watch_dir).resolve()
        if not watch_path.is_dir():
            print(f"[code_watcher] skip non-dir: {watch_path}")
            continue

        handler = CodeChangeHandler(str(watch_path), ignore_patterns)
        observer.schedule(handler, str(watch_path), recursive=True)
        handlers.append(handler)
        print(f"[code_watcher] watching: {watch_path}")

    observer.start()
    print(f"[code_watcher] running (snapshot interval: {interval_s}s)")

    stop = False

    def on_signal(signum, frame):
        nonlocal stop
        print(f"\n[code_watcher] received signal {signum}, stopping...")
        stop = True

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)

    try:
        while not stop:
            time.sleep(interval_s)
            all_changes = []
            for h in handlers:
                all_changes.extend(h.drain())
            if all_changes:
                active_file = infer_active_file()
                write_snapshot(all_changes, config, active_file)
    except KeyboardInterrupt:
        pass
    finally:
        observer.stop()
        observer.join()
        print("[code_watcher] stopped")


if __name__ == "__main__":
    main()
