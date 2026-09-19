"""诊断线程异常：列出所有活跃线程的名称、调用栈、创建者。

Usage:
    python tools/diagnose_threads.py         # 输出到终端
    python tools/diagnose_threads.py --loop  # 每 5 秒输出一次
"""
from __future__ import annotations

import sys
import threading
import time
import traceback
from collections import Counter
from pathlib import Path

# 加项目根到 sys.path
sys.path.insert(0, str(Path(__file__).parent.parent))


def analyze_threads() -> dict:
    """分析当前所有线程。"""
    threads = threading.enumerate()
    total = len(threads)

    # 按名称前缀分组
    names = [t.name for t in threads]
    prefixes = Counter()
    for name in names:
        # 提取前缀（数字前的部分或整个名称）
        if "-" in name:
            prefix = name.split("-")[0]
        elif "_" in name and name.split("_")[-1].isdigit():
            prefix = "_".join(name.split("_")[:-1])
        else:
            prefix = name
        prefixes[prefix] += 1

    # 守护线程数
    daemon_count = sum(1 for t in threads if t.daemon)

    return {
        "total": total,
        "daemon": daemon_count,
        "non_daemon": total - daemon_count,
        "by_prefix": prefixes,
        "threads": threads,
    }


def print_report(stats: dict, verbose: bool = False) -> None:
    """打印线程报告。"""
    print(f"\n{'='*70}")
    print(f"线程总数: {stats['total']} (守护: {stats['daemon']}, 非守护: {stats['non_daemon']})")
    print(f"{'='*70}")

    print("\n按前缀分组:")
    for prefix, count in stats["by_prefix"].most_common(20):
        print(f"  {prefix:30s} {count:4d}")

    if verbose:
        print("\n详细列表（前 30 个）:")
        for i, t in enumerate(stats["threads"][:30], 1):
            daemon_mark = "[D]" if t.daemon else "   "
            print(f"  {i:3d}. {daemon_mark} {t.name}")


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--loop", action="store_true", help="每 5 秒输出一次")
    parser.add_argument("--verbose", "-v", action="store_true", help="显示详细列表")
    args = parser.parse_args()

    if args.loop:
        print("每 5 秒采样一次线程状态，Ctrl+C 退出")
        try:
            while True:
                stats = analyze_threads()
                print_report(stats, verbose=args.verbose)
                time.sleep(5)
        except KeyboardInterrupt:
            print("\n已停止")
    else:
        stats = analyze_threads()
        print_report(stats, verbose=args.verbose)


if __name__ == "__main__":
    main()
