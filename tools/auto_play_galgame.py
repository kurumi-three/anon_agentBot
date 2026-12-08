"""手动跑一次 galgame 自动游玩循环（命令行入口）。

这是给人用的验证入口，不是产品功能：产品路径是模型经 function calling 调
detect_game_state / click_game_window。这里把 GalgamePlayer 直接接到终端，
方便观察状态机在真实游戏上的表现。

安全说明：
- 会**真的点击**目标窗口，除非加 --dry-run
- 仍受 tools.uiAutomation 门控：没开启时循环会立刻停下并说明原因
- 「截图排除应用」（privacy.excludedProcesses）里的进程一律不截图、不操作

用法：
    # 先列窗口，拿到标题
    uv run --locked python tools/auto_play_galgame.py --list

    # 只观察不点击（推荐先跑这个看判定准不准）
    uv run --locked python tools/auto_play_galgame.py --title "游戏名" --dry-run --rounds 10

    # 真的自动玩（需先在 app-config 打开 tools.uiAutomation.enabled）
    uv run --locked python tools/auto_play_galgame.py --title "游戏名" --rounds 50
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
# The official plugins (Gal, QQ) live outside the personai package since
# decision 0014; load them from the source tree under personai_official.
from personai.plugins.official import load_sources_for_development  # noqa: E402

load_sources_for_development()


def _safe(text: str) -> str:
    """Windows 控制台常是 GBK，遇到日文/特殊符号会 UnicodeEncodeError。"""
    encoding = sys.stdout.encoding or "utf-8"
    return str(text).encode(encoding, errors="replace").decode(encoding)


def _list_windows() -> int:
    from personai.perception.desktop_privacy import load_privacy_rules, normalize_process
    from personai_official.gal import window_control as window_control

    if not window_control.available():
        print("win32gui 不可用（仅 Windows 支持）")
        return 2

    windows = window_control.list_windows()
    if not windows:
        print("没有枚举到可见窗口")
        return 1

    # 与截图工具同一条规则：用户在「截图排除应用」里填的进程不截、不操作。
    excluded = load_privacy_rules().excluded_processes
    print(f"可见窗口 {len(windows)} 个（按面积降序）：")
    for i, w in enumerate(windows):
        blocked = normalize_process(w.process) in excluded
        flag = "BLOCK" if blocked else "ok   "
        print(
            _safe(
                f"  [{i:2d}] {flag} {w.width:5d}x{w.height:<5d} "
                f"proc={w.process!r}  title={w.title!r}"
            )
        )
    print("\n提示：--title 传一段足够独特的标题关键字（太短会误匹配到别的窗口）")
    return 0


def _choose_interactive(options: list[str]) -> int:
    """把选项打到终端让人选；直接回车 = 选第一个。"""
    print(_safe("\n  遇到选项："))
    for i, text in enumerate(options):
        print(_safe(f"    [{i}] {text}"))
    try:
        raw = input("  选第几个？(回车=0)： ").strip()
    except (EOFError, KeyboardInterrupt):
        return 0
    if not raw:
        return 0
    try:
        return int(raw)
    except ValueError:
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="galgame 自动游玩（手动验证入口）")
    parser.add_argument("--list", action="store_true", help="列出可见窗口后退出")
    parser.add_argument("--title", default="", help="目标窗口标题正则")
    parser.add_argument("--rounds", type=int, default=20, help="最多推进多少轮")
    parser.add_argument(
        "--interval", type=float, default=2.0, help="每轮最小间隔秒数（默认 2）"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只观察与打印判定，不发送任何点击/按键",
    )
    parser.add_argument(
        "--interactive",
        action="store_true",
        help="遇到选项时在终端问你选哪个（默认自动选第一个）",
    )
    parser.add_argument(
        "--commentary",
        action="store_true",
        help="接入桌宠 LLM：基于画面选选项 + 偶尔吐一句槽（用默认模型配置）",
    )
    args = parser.parse_args()

    if args.list:
        return _list_windows()

    if not args.title:
        print("必须指定 --title（先用 --list 查看窗口标题）")
        return 2

    from personai_official.gal import window_control as window_control

    if not window_control.available():
        print("win32gui 不可用（仅 Windows 支持）")
        return 2

    window = window_control.find_window_by_title(args.title)
    if window is None:
        print(_safe(f"找不到标题匹配 {args.title!r} 的可见窗口"))
        return 1

    print(_safe(f"目标窗口：{window.title!r}"))
    print(_safe(f"  进程 {window.process}  尺寸 {window.width}x{window.height}"))

    if args.dry_run:
        return _run_dry(window, args)

    return _run_live(args)


def _run_dry(window, args) -> int:
    """只观察：截图 → OCR → 判定 → 打印该做什么，但不动手。"""
    import time

    from personai.perception.ocr_service import get_ocr_service
    from personai_official.gal.player import decide_action
    from personai_official.gal.screen_capture import capture_window
    from personai_official.gal import galgame_detector as galgame_detector, window_control

    print(f"\n[dry-run] 只观察 {args.rounds} 轮，不会点击任何东西\n")
    history: list[str] = []

    for round_idx in range(1, args.rounds + 1):
        current = window_control.get_window_handle(window.hwnd) or window
        image = capture_window(current)
        if image is None:
            print(f"  round={round_idx} 截图失败")
            history.append("unknown")
            time.sleep(args.interval)
            continue

        ocr_results = get_ocr_service().extract_text(image)
        state, metadata = galgame_detector.detect_game_state(
            "",
            ocr_results,
            frame_width=image.width,
            frame_height=image.height,
        )
        metadata = galgame_detector.scale_targets_to_window(
            metadata,
            image_size=(image.width, image.height),
            window_size=(current.width, current.height),
        )
        history.append(state)
        action = decide_action(state, metadata, state_history=history)

        print(
            _safe(
                f"  round={round_idx:3d} state={state:<9s} "
                f"action={action.kind:<6s} ocr={len(ocr_results):2d}块  {action.reason}"
            )
        )
        if state == "choice":
            for i, (text, target) in enumerate(metadata.get("choices") or []):
                print(_safe(f"        [{i}] {text!r} -> ({target.x}, {target.y})"))
        elif action.target is not None:
            print(f"        会点击 -> ({action.target.x}, {action.target.y})")

        if action.is_terminal:
            print(f"\n  终止：{action.reason}")
            break
        time.sleep(args.interval)

    print("\n[dry-run] 结束，没有发送任何输入")
    return 0


def _run_live(args) -> int:
    """真的自动玩。"""
    from personai_official.gal.player import GalgamePlayer
    from personai.tools.policy import load_uiautomation_config

    cfg = load_uiautomation_config()
    if not cfg.enabled:
        print(
            "\ntools.uiAutomation.enabled 未开启 —— 循环会被安全门控拒绝。\n"
            "要真跑，请在 .personai/app-config.json 写：\n"
            '  {"tools": {"uiAutomation": {"enabled": true, '
            '"allowedProcesses": ["你的游戏.exe"]}}}\n'
            "或先用 --dry-run 观察判定准确度。"
        )
        return 2

    choose_fn = _choose_interactive if args.interactive else None

    commentary = None
    on_comment = None
    if args.commentary:
        from personai_official.gal.gal_commentary_agent import (
            GalCommentaryAgent,
            GalCommentaryConfig,
        )

        commentary = GalCommentaryAgent(
            config=GalCommentaryConfig(enabled=True, provider_mode="default")
        )

        def on_comment(text: str) -> None:
            print(_safe(f"\n[桌宠] {text}\n"))

    player = GalgamePlayer(
        args.title,
        choose_fn=choose_fn,
        interval_seconds=args.interval,
        max_rounds=args.rounds,
        commentary_agent=commentary,
        on_comment=on_comment,
    )

    print(f"\n开始自动游玩（最多 {args.rounds} 轮，Ctrl+C 停止）\n")
    try:
        stats = player.run()
    except KeyboardInterrupt:
        player.stop()
        print("\n已手动中断")
        return 0

    print("\n=== 结束 ===")
    print(f"  轮数：{stats.rounds}")
    print(f"  点击：{stats.clicks}")
    print(f"  做出选择：{stats.choices_made}")
    print(_safe(f"  停止原因：{stats.stopped_reason}"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
