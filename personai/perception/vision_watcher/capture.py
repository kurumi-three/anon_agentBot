"""屏幕截图模块

使用 mss 库高效截取屏幕，计算内容变化
"""

import base64
import time
from io import BytesIO
from pathlib import Path
from typing import Optional

try:
    import mss
    import mss.tools
    from PIL import Image
except ImportError as e:
    print(f"[Capture] 缺少依赖: {e}")
    print("请运行: pip install mss pillow")
    raise


class ScreenCapture:
    """屏幕截图器"""

    def __init__(self):
        self.sct = mss.mss()
        self.last_pixels: Optional[list[int]] = None

    def capture_primary_monitor(self) -> Image.Image:
        """截取主显示器"""
        # monitor 1 是主显示器（monitor 0 是所有显示器合并）
        monitor = self.sct.monitors[1]
        screenshot = self.sct.grab(monitor)

        # 转换为 PIL Image
        img = Image.frombytes("RGB", screenshot.size, screenshot.bgra, "raw", "BGRX")
        return img

    def resize_for_api(self, img: Image.Image, max_size: int = 1024) -> Image.Image:
        """调整图片大小以节省 API 费用（vision model 按像素计费）"""
        width, height = img.size

        if width <= max_size and height <= max_size:
            return img

        # 按比例缩放
        if width > height:
            new_width = max_size
            new_height = int(height * (max_size / width))
        else:
            new_height = max_size
            new_width = int(width * (max_size / height))

        return img.resize((new_width, new_height), Image.Resampling.LANCZOS)

    def image_to_base64(self, img: Image.Image, format: str = "PNG") -> str:
        """将 PIL Image 转换为 base64 字符串"""
        buffer = BytesIO()
        img.save(buffer, format=format)
        buffer.seek(0)
        return base64.b64encode(buffer.read()).decode("utf-8")

    @staticmethod
    def _downsample_pixels(img: Image.Image) -> list[int]:
        """缩到 8x8 灰度，返回像素列表——变化检测的廉价指纹。"""
        tiny = img.resize((8, 8), Image.Resampling.LANCZOS).convert("L")
        # tobytes() 对 "L" 模式返回逐像素字节，list() 得到 int 列表（稳定，无弃用警告）。
        return list(tiny.tobytes())

    @staticmethod
    def change_ratio(pixels_a: list[int], pixels_b: list[int]) -> float:
        """两帧缩略图的平均归一化亮度差异率（0~1）。

        每像素亮度差求和后除以 (像素数 × 255)：0 = 完全相同，1 = 全反相。
        比纯哈希相等更平滑，能用一个阈值过滤光标闪烁 / 时钟跳动这类小扰动。
        """
        if not pixels_a or len(pixels_a) != len(pixels_b):
            return 1.0
        total = sum(abs(a - b) for a, b in zip(pixels_a, pixels_b))
        return total / (len(pixels_a) * 255)

    def has_significant_change(self, img: Image.Image, threshold: float = 0.05) -> bool:
        """检测屏幕内容相比上一帧是否有显著变化。

        threshold 是 change_ratio 的判定门限（0~1）：差异率 >= threshold 才算"有变化"。
        数值越大越挑剔（需要更多变化才触发分析），用于跳过无关小扰动、省 vision API 调用。
        默认 0.05 ≈ 全屏平均亮度变化 5%。
        """
        current_pixels = self._downsample_pixels(img)

        if self.last_pixels is None:
            self.last_pixels = current_pixels
            return True

        if self.change_ratio(current_pixels, self.last_pixels) >= threshold:
            self.last_pixels = current_pixels
            return True

        return False

    def capture_and_encode(
        self, max_size: int = 1024, threshold: float = 0.05
    ) -> tuple[str, bool]:
        """
        截图、调整大小、编码为 base64

        Args:
            max_size: 送往 API 前的最大边长（像素），用于压低按像素计费的成本。
            threshold: 变化检测门限（见 has_significant_change）；低于此值跳过分析。

        Returns:
            (base64_string, has_change)
        """
        img = self.capture_primary_monitor()
        has_change = self.has_significant_change(img, threshold)

        if not has_change:
            return "", False

        # 调整大小以节省 API 费用
        img_resized = self.resize_for_api(img, max_size)

        # 转换为 base64
        b64 = self.image_to_base64(img_resized, format="JPEG")  # JPEG 更小

        return b64, True


def test_capture():
    """测试截图功能"""
    capturer = ScreenCapture()

    print("[Test] 截取屏幕...")
    img = capturer.capture_primary_monitor()
    print(f"[Test] 截图尺寸: {img.size}")

    print("[Test] 调整大小...")
    img_resized = capturer.resize_for_api(img, max_size=512)
    print(f"[Test] 调整后: {img_resized.size}")

    print("[Test] 转换为 base64...")
    b64 = capturer.image_to_base64(img_resized, format="JPEG")
    print(f"[Test] base64 长度: {len(b64)} 字符")

    print("[Test] 保存测试截图...")
    test_path = Path(__file__).resolve().parents[3] / ".personai" / "test-screenshot.jpg"
    img_resized.save(test_path, format="JPEG")
    print(f"[Test] 已保存到: {test_path}")


if __name__ == "__main__":
    test_capture()
