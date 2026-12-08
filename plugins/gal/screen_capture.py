"""窗口区域截图：给 OCR / 状态识别喂图。

两种抓图方式，**默认 mss + 切前台**：
1. **mss 屏幕抓取**（默认）：截前把目标窗口切到前台，再用 mss 抓屏幕区域。
   - galgame 多用 DirectX 渲染，PrintWindow 抓到的是黑屏；mss 抓屏幕能拿到真实画面
   - 切前台是因为 mss 截的是屏幕区域，窗口被盖住会截到盖的窗口
   - 切前台用 AttachThreadInput 绕过 SetForegroundWindow 的权限限制
2. **PrintWindow**（可选后备）：从窗口缓冲抓，不需前台；但 DirectX 游戏会黑屏

坐标约定（整个 automation 包共用）：
- 截图只覆盖窗口矩形，图片左上角 = 窗口左上角
- OCR 返回的 bbox 直接就是「相对窗口坐标」，可交给 input_sender 用
"""
from __future__ import annotations

from typing import Optional

from personai.common.log import get_logger
from personai.perception.desktop_privacy import CaptureExcludedError, check_window_capture
from personai.platform_adapter import desktop
from .types import WindowHandle

_log = get_logger("automation.screen_capture")

# 让本进程 DPI aware：GetWindowRect / mss / ScreenToClient 统一在物理像素空间。
# 否则 DPI unaware 下 GetWindowRect 返回逻辑像素、mss 截到物理像素，坐标对不上，
# 点击会越界（物理 y=1203 > 逻辑 height=1152 → PostMessage 越界）。
# 尽早调用（模块加载时）；已设置过的进程调用会失败，忽略即可。
desktop.make_dpi_aware()


def _bring_to_front(hwnd: int) -> None:
    """把窗口切到前台（桌面适配层用 AttachThreadInput 绕过 SetForegroundWindow 的限制）。

    galgame 自动游玩需要 mss 截屏幕区域，游戏必须在前台才能截到真实画面。
    """
    try:
        desktop.bring_to_front(hwnd)
    except Exception as exc:  # noqa: BLE001
        _log.debug("切前台失败: %s", exc)


def _capture_via_printwindow(window: WindowHandle):
    """用 PrintWindow 从窗口缓冲抓图。窗口被盖住也能截到；DirectX 画面可能是黑的。

    GetWindowRect 在高 DPI 下可能返回逻辑像素，PrintWindow 输出的 bitmap
    尺寸与其一致；后续 scale_targets_to_window 会处理坐标到窗口空间的映射。
    """
    try:
        return desktop.capture_window_buffer(window.hwnd)
    except Exception as exc:  # noqa: BLE001
        _log.debug("PrintWindow 抓图失败: %s", exc)
        return None


def _capture_via_mss(window: WindowHandle, region: Optional[dict]):
    """mss 屏幕区域抓取。被盖住会截到盖的窗口。"""
    if window.width <= 0 or window.height <= 0:
        return None

    off_x, off_y = 0, 0
    width, height = window.width, window.height
    if isinstance(region, dict):
        off_x = max(0, int(region.get("x") or 0))
        off_y = max(0, int(region.get("y") or 0))
        req_w = int(region.get("width") or 0)
        req_h = int(region.get("height") or 0)
        width = req_w if req_w > 0 else window.width - off_x
        height = req_h if req_h > 0 else window.height - off_y
        width = min(width, window.width - off_x)
        height = min(height, window.height - off_y)
        if width <= 0 or height <= 0:
            return None

    try:
        image = desktop.capture_screen_box(window.x + off_x, window.y + off_y, width, height)
    except Exception as exc:  # noqa: BLE001
        _log.warning("mss 截取失败: %s", exc)
        return None
    if image is None:
        _log.warning("截图依赖缺失（需要 mss + pillow）")
    return image


class CaptureNeedsForegroundError(RuntimeError):
    """只读截图不切换窗口；目标被遮挡且后台截取不可用时由调用方提示用户。"""


def capture_window_read_only(window: WindowHandle, *, region: Optional[dict] = None):
    """给只读工具用的截图：不切换前台、不抢焦点（决定 0013 的顺带问题）。

    目标已在前台时直接抓屏幕区域；否则用 PrintWindow 从窗口缓冲抓（窗口
    被遮挡也能截到）。两条路都不行——典型是 DirectX 游戏在后台、或缺 MFC
    运行库——时抛 CaptureNeedsForegroundError，由工具请用户把窗口切到前台，
    而不是替用户切换。
    """
    from . import window_control

    check_window_capture(window.process)
    if window_control.is_window_foreground(window.hwnd):
        image = _capture_via_mss(window, region)
        check_window_capture(window.process)
        return image
    image = _capture_via_printwindow(window)
    check_window_capture(window.process)
    if image is None:
        raise CaptureNeedsForegroundError(
            f"窗口 {window.title!r} 不在前台，且无法在后台截取（DirectX 画面或缺少 MFC 运行库）。"
            "请把它切到前台后再试；只读识别不会替你切换窗口。")
    if region:
        image = _crop_region(image, window, region)
    return image


def _crop_region(image, window: WindowHandle, region: dict):
    """PrintWindow 截的是整窗；按窗口坐标裁出子区域（与 mss 路径的取值一致）。"""
    off_x = max(0, int(region.get("x") or 0))
    off_y = max(0, int(region.get("y") or 0))
    req_w = int(region.get("width") or 0)
    req_h = int(region.get("height") or 0)
    # PrintWindow 的位图可能是逻辑像素，按位图与窗口的比例换算。
    scale_x = image.width / window.width if window.width > 0 else 1.0
    scale_y = image.height / window.height if window.height > 0 else 1.0
    width = req_w if req_w > 0 else window.width - off_x
    height = req_h if req_h > 0 else window.height - off_y
    width = min(width, window.width - off_x)
    height = min(height, window.height - off_y)
    if width <= 0 or height <= 0:
        return None
    left, top = int(off_x * scale_x), int(off_y * scale_y)
    return image.crop((left, top, left + int(width * scale_x), top + int(height * scale_y)))


def capture_window(
    window: WindowHandle,
    *,
    region: Optional[dict] = None,
    bring_to_front: bool = True,
):
    """截取窗口画面，返回 PIL Image；失败返回 None。

    默认 mss + 切前台：截前把窗口切到最前，再用 mss 抓屏幕区域。
    galgame 多用 DirectX 渲染，PrintWindow 会黑屏；mss 抓屏幕能拿到真实画面，
    但要求窗口不被盖住，所以要先切前台。只给自动游玩循环用（它本来就要
    点击这个窗口）；模型调用的只读工具用 capture_window_read_only。

    Args:
        window: 目标窗口
        region: 窗口内子区域（仅 mss 路径生效）
        bring_to_front: 截前是否切前台（默认 True）
    """
    check_window_capture(window.process)
    # 先试 PrintWindow：对 GDI 渲染的游戏能直接抓（不抢焦点）
    if region is None and not bring_to_front:
        img = _capture_via_printwindow(window)
        if img is not None:
            check_window_capture(window.process)
            return img

    # mss 需要窗口在前台
    if bring_to_front:
        _bring_to_front(window.hwnd)

    check_window_capture(window.process)
    image = _capture_via_mss(window, region)
    check_window_capture(window.process)
    return image


def region_offset(region: Optional[dict]) -> tuple[int, int]:
    """返回 region 的 (x, y) 偏移，供把子区域内 bbox 还原成窗口坐标。"""
    if not isinstance(region, dict):
        return (0, 0)
    return (max(0, int(region.get("x") or 0)), max(0, int(region.get("y") or 0)))
