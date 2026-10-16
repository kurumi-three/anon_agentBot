"""低开销进程资源诊断；只记录数值，不采集屏幕、音频或消息内容。"""
from __future__ import annotations

import os
import threading
import time

from personai.common.log import get_logger

_log = get_logger("resource_monitor")


class ResourceMonitor:
    def __init__(self, interval_seconds: float = 5.0) -> None:
        self.interval = max(1.0, float(interval_seconds))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._was_high = False
        self._last_warning_at = float("-inf")

    def _report(self, cpu: float, mem: float, threads: int, now: float) -> None:
        high = cpu >= 20.0 or mem >= 800.0 or threads >= 80
        if high and (not self._was_high or now - self._last_warning_at >= 60):
            self._last_warning_at = now
            # 线程数异常时输出线程详情
            thread_detail = ""
            if threads >= 80:
                thread_detail = self._get_thread_breakdown(threads)
            _log.warning(
                "资源偏高：cpu=%.1f%%（100%%约一个逻辑核） memory=%.0fMB threads=%d%s",
                cpu, mem, threads, thread_detail,
            )
        elif not high and self._was_high:
            _log.info("资源恢复：cpu=%.1f%% memory=%.0fMB threads=%d", cpu, mem, threads)
        self._was_high = high

    def _get_thread_breakdown(self, total: int | None = None) -> str:
        """获取线程名称分组统计。"""
        try:
            from collections import Counter
            all_threads = threading.enumerate()
            prefixes = Counter()
            for t in all_threads:
                name = t.name
                # chat-api-{uuid} → chat-api
                if name.startswith("chat-api-"):
                    prefix = "chat-api"
                # Thread-123 → Thread
                elif name.startswith("Thread-") and name.split("-")[-1].isdigit():
                    prefix = "Thread"
                # 其他带数字后缀的
                elif "_" in name and name.split("_")[-1].isdigit():
                    prefix = "_".join(name.split("_")[:-1])
                else:
                    prefix = name
                prefixes[prefix] += 1

            top5 = prefixes.most_common(5)
            if not top5:
                return ""
            parts = [f"Python线程={len(all_threads)}"]
            if total is not None:
                parts.append(f"原生/其他线程约={max(0, total - len(all_threads))}")
            parts.extend(f"{name}={count}" for name, count in top5)
            return " [" + ", ".join(parts) + "]"
        except Exception:  # noqa: BLE001
            return ""

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="resource-monitor", daemon=True)
        self._thread.start()
        _log.info("资源诊断已启动（每 %.0f 秒，仅记录 CPU/内存/线程数）", self.interval)

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None

    def _run(self) -> None:
        try:
            import psutil
            proc = psutil.Process(os.getpid())
            proc.cpu_percent(None)
        except Exception as exc:  # noqa: BLE001
            _log.info("资源诊断不可用（psutil）：%s", exc)
            return
        while not self._stop.wait(self.interval):
            try:
                cpu = proc.cpu_percent(None)
                mem = proc.memory_info().rss / (1024 * 1024)
                threads = proc.num_threads()
                # 仍每 5 秒检查，但持续超限每分钟最多提醒一次，恢复时记录一次。
                self._report(cpu, mem, threads, time.monotonic())
            except Exception:  # noqa: BLE001
                return
