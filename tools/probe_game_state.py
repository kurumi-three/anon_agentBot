"""实机探测：截指定窗口 → OCR → 状态判定。只读，绝不点击。

用法（在项目根、用 venv）:
  uv run --locked python tools/probe_game_state.py              # 前台窗口
  uv run --locked python tools/probe_game_state.py --title Edge  # 标题正则
  uv run --locked python tools/probe_game_state.py --list        # 列出可见窗口
  uv run --locked python tools/probe_game_state.py --title Edge --save shot.png
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

# 允许从任意 cwd 直接跑
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
# The official plugins (Gal, QQ) live outside the personai package since
# decision 0014; load them from the source tree under personai_official.
from personai.plugins.official import load_sources_for_development  # noqa: E402

load_sources_for_development()

# Windows 控制台默认 GBK，窗口标题里的 emoji/特殊字符会炸；统一成 utf-8 并 replace
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def _list_windows() -> None:
    from personai_official.gal import window_control as window_control
    import win32gui

    wins: list = []

    def cb(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd) or ""
        if not title.strip():
            return True
        wh = window_control.get_window_handle(hwnd)
        if wh and wh.width > 200 and wh.height > 200:
            wins.append(wh)
        return True

    win32gui.EnumWindows(cb, None)
    seen: set[tuple[str, str]] = set()
    out = []
    for w in wins:
        key = (w.title, w.process)
        if key in seen:
            continue
        seen.add(key)
        out.append(w)
    out.sort(key=lambda w: w.width * w.height, reverse=True)
    print(f"可见窗口 {len(out)} 个：")
    for i, w in enumerate(out):
        ok, err = window_control.verify_click_safe(w, w.width // 2, w.height // 2)
        flag = "SAFE " if ok else "BLOCK"
        print(
            f"  [{i:2d}] {flag} {w.width:4d}x{w.height:<4d}  "
            f"proc={w.process!r:36s}  title={w.title!r}"
        )
        if not ok:
            print(f"         ↳ {err}")


def _probe(title: str, save: str) -> int:
    from personai_official.gal import window_control as window_control, galgame_detector
    from personai.perception.ocr_service import get_ocr_service
    from personai_official.gal.screen_capture import capture_window

    if title:
        window = window_control.find_window_by_title(title)
        if window is None:
            print(f"没有找到标题匹配 {title!r} 的可见窗口。用 --list 看有哪些。")
            return 1
    else:
        window = window_control.get_foreground_window()
        if window is None:
            print("无法获取前台窗口。")
            return 1

    print(
        f"目标：{window.title!r}\n"
        f"  进程 {window.process}  尺寸 {window.width}x{window.height}  "
        f"屏幕位置 ({window.x},{window.y})"
    )
    ok, err = window_control.verify_click_safe(
        window, window.width // 2, window.height // 2
    )
    print(f"  安全校验：{'通过' if ok else '拒绝 — ' + err}")

    image = capture_window(window)
    if image is None:
        print("截图失败。")
        return 1
    print(f"  截图：{image.width}x{image.height}")
    if save:
        path = Path(save)
        path.parent.mkdir(parents=True, exist_ok=True)
        image.save(path)
        print(f"  已保存：{path.resolve()}")

    print("  OCR 中（首次加载模型可能要几秒）…")
    blocks = get_ocr_service().extract_text(image)

    print(f"  OCR 文本块：{len(blocks)}")
    for b in blocks[:30]:
        x, y, w, h = b.bbox
        print(f"    conf={b.confidence:.2f}  bbox=({x},{y},{w},{h})  {b.text!r}")
    if len(blocks) > 30:
        print(f"    … 另有 {len(blocks) - 30} 块省略")

    state, meta = galgame_detector.detect_game_state(
        "",
        blocks,
        frame_width=image.width,
        frame_height=image.height,
    )
    meta = galgame_detector.scale_targets_to_window(
        meta,
        image_size=(image.width, image.height),
        window_size=(window.width, window.height),
    )
    print(f"\n状态判定：{state}")
    choices = meta.get("choices") or []
    if choices:
        print(f"  选项 {len(choices)} 个（坐标相对窗口，可直接用于点击）：")
        for i, (text, tgt) in enumerate(choices):
            print(f"    [{i}] {text!r}  → ({tgt.x}, {tgt.y})")
    btn = meta.get("continue_button")
    if btn is not None:
        print(f"  继续按钮 → ({btn.x}, {btn.y})  {btn.description}")
    if state == "unknown" and not blocks:
        print("  提示：无文字被识别。可能是画面本身无字，或 OCR 模型未就绪。")
    elif state == "unknown":
        print(
            "  提示：有文字但未匹配对话/选项/菜单启发式。"
            "对普通网页/桌面这是正常的；对 galgame 可能要调阈值。"
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="只读探测游戏窗口状态")
    parser.add_argument("--title", default="", help="窗口标题正则；省略=前台窗口")
    parser.add_argument("--list", action="store_true", help="列出可见窗口后退出")
    parser.add_argument(
        "--save",
        default="",
        help="把截图存到此路径（如 .personai/probe.png）",
    )
    args = parser.parse_args(argv)

    if not __import__(
        "personai_official.gal.window_control", fromlist=["available"]
    ).available():
        print("win32gui 不可用（仅 Windows）。")
        return 2

    if args.list:
        _list_windows()
        return 0
    return _probe(args.title, args.save)


if __name__ == "__main__":
    raise SystemExit(main())
