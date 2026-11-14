"""OCR 文字识别服务（RapidOCR，onnxruntime 后端）。

懒加载模型、缓存结果、输出结构化文本 + 边界框。

为什么是 RapidOCR：它用的就是 PaddleOCR 的 PP-OCR 检测/识别模型导出的 ONNX，
中英混合同一套权重，但只依赖 onnxruntime（约 50 MB），不用把整个 Paddle
深度学习框架（含 pandas/paddlex，近 700 MB）打进包；启动更快，也没有
Paddle 3.x 的 oneDNN 崩溃。

同时兼容两代包：`rapidocr`（3.x，随包带 PP-OCRv6 小模型，返回
RapidOCROutput 对象，支持线程数配置）和旧的 `rapidocr_onnxruntime`
（1.x，返回 `[[box, text, score], ...]` 列表）。装哪个都能跑。
"""
from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from personai.common.log import get_logger

_log = get_logger("perception.ocr_service")


@dataclass(frozen=True)
class OCRResult:
    """OCR 识别结果（单个文本块）。"""

    text: str
    confidence: float
    bbox: tuple[int, int, int, int]  # (x, y, width, height)

_instance: Optional["OCRService"] = None
_instance_lock = threading.Lock()

# 缓存帧数上限：识别结果按图片内容哈希缓存，避免同一画面反复推理
_CACHE_MAX = 10

# 留出 CPU 给桌宠和游戏；只限制单次推理的并行度，不是整个进程的线程上限。
OCR_CPU_THREADS = 2

# 3.x 的构造参数。galgame 文字基本水平，方向分类整段关掉省一次模型加载。
# engine_type 等枚举字段不能在 params 里传（会报 Enum 类型错误），只能靠
# config.yaml 默认值，好在默认就是 onnxruntime + PP-OCRv6 小模型（随包自带）。
RAPIDOCR_PARAMS: dict[str, Any] = {
    "Global.use_cls": False,
    "Global.log_level": "warning",
    "EngineConfig.onnxruntime.intra_op_num_threads": OCR_CPU_THREADS,
    "EngineConfig.onnxruntime.inter_op_num_threads": 1,
}


def _bbox_from_points(points: Any) -> Optional[tuple[int, int, int, int]]:
    """把四点多边形（或任意点集）压成 (x, y, width, height)。"""
    try:
        xs = [float(p[0]) for p in points]
        ys = [float(p[1]) for p in points]
    except (TypeError, ValueError, IndexError):
        return None
    if not xs or not ys:
        return None
    x_min, x_max = int(min(xs)), int(max(xs))
    y_min, y_max = int(min(ys)), int(max(ys))
    return (x_min, y_min, max(0, x_max - x_min), max(0, y_max - y_min))


def _parse_v3_result(raw: Any) -> list[OCRResult]:
    """解析 rapidocr 3.x 的 RapidOCROutput（boxes / txts / scores 三个并列序列）。

    没检测到文字时三个属性都是 None；对象不认识时安静返回空，交给 v1 解析。
    """
    txts = getattr(raw, "txts", None)
    if txts is None or isinstance(raw, (list, tuple)):
        return []
    boxes = getattr(raw, "boxes", None)
    scores = getattr(raw, "scores", None)
    boxes_list = list(boxes) if boxes is not None else []
    scores_list = list(scores) if scores is not None else []
    out: list[OCRResult] = []
    for idx, text in enumerate(txts):
        value = str(text or "").strip()
        if not value:
            continue
        try:
            conf = float(scores_list[idx])
        except (IndexError, TypeError, ValueError):
            conf = 0.0
        bbox = (0, 0, 0, 0)
        if idx < len(boxes_list):
            parsed = _bbox_from_points(boxes_list[idx])
            if parsed is not None:
                bbox = parsed
        out.append(OCRResult(text=value, confidence=conf, bbox=bbox))
    return out


def _parse_v1_result(raw: Any) -> list[OCRResult]:
    """解析 rapidocr_onnxruntime 1.x 的列表结构 [[box, text, score], ...]。

    分数在 1.x 里是字符串；无结果时整个 raw 是 None。
    """
    out: list[OCRResult] = []
    if not isinstance(raw, (list, tuple)):
        return out
    for line in raw:
        if not isinstance(line, (list, tuple)) or len(line) < 3:
            continue
        points, text, score = line[0], line[1], line[2]
        value = str(text or "").strip()
        if not value:
            continue
        try:
            conf = float(score)
        except (TypeError, ValueError):
            conf = 0.0
        bbox = _bbox_from_points(points) or (0, 0, 0, 0)
        out.append(OCRResult(text=value, confidence=conf, bbox=bbox))
    return out


def parse_ocr_output(raw: Any) -> list[OCRResult]:
    """两代返回结构都能吃；认不出来就是空，绝不抛。"""
    results = _parse_v3_result(raw)
    if not results:
        results = _parse_v1_result(raw)
    return results


class OCRService:
    """OCR 服务（懒加载；模型随 rapidocr 包自带，首次加载不联网）。

    屏幕感知线程与对话里的工具会同时用它：模型只加载一次，推理串行
    （引擎实例不保证可重入，且单次推理已限制 CPU 线程数），缓存另有一把锁。
    """

    def __init__(self) -> None:
        self._ocr: Any = None
        self._load_failed = False  # 失败后不反复重试（避免每帧都卡在加载上）
        self._cache: "OrderedDict[str, list[OCRResult]]" = OrderedDict()
        self._load_lock = threading.Lock()
        self._run_lock = threading.Lock()
        self._cache_lock = threading.Lock()

    # ── 模型加载 ──

    def _ensure_loaded(self) -> bool:
        if self._ocr is not None:
            return True
        if self._load_failed:
            return False
        with self._load_lock:
            if self._ocr is not None:
                return True
            if self._load_failed:
                return False
            return self._load()

    def _load(self) -> bool:
        engine_cls: Any = None
        legacy = False
        try:
            from rapidocr import RapidOCR as engine_cls  # 3.x
        except ImportError:
            try:
                from rapidocr_onnxruntime import RapidOCR as engine_cls  # 1.x
                legacy = True
            except ImportError as exc:
                _log.warning("RapidOCR 未安装，OCR 能力不可用: %s", exc)
                self._load_failed = True
                return False

        try:
            _log.info("加载 RapidOCR 模型...")
            if legacy:
                # 1.x 没有线程数开关；只能关掉方向分类省一次推理。
                self._ocr = engine_cls(use_angle_cls=False, print_verbose=False)
            else:
                self._ocr = engine_cls(params=dict(RAPIDOCR_PARAMS))
            _log.info("RapidOCR 就绪")
            return True
        except Exception as exc:  # noqa: BLE001
            _log.warning("RapidOCR 加载失败，OCR 能力降级为不可用: %s", exc)
            self._load_failed = True
            self._ocr = None
            return False

    @property
    def load_failed(self) -> bool:
        return self._load_failed

    # ── 识别 ──

    def _run_ocr(self, img_input: Any) -> Any:
        """调用底层引擎；1.x 返回 (result, elapse) 元组，3.x 返回结果对象。"""
        raw = self._ocr(img_input)
        if isinstance(raw, tuple) and len(raw) == 2 and not hasattr(raw, "txts"):
            return raw[0]
        return raw

    def extract_text(
        self,
        image: Any,
        *,
        use_cache: bool = True,
        min_confidence: float = 0.0,
    ) -> list[OCRResult]:
        """识别图片文字，返回文本 + 置信度 + 边界框（按置信度降序）。

        Args:
            image: PIL Image、numpy array、或图片路径
            use_cache: 相同画面复用上次结果
            min_confidence: 低于此置信度的结果丢弃

        Returns:
            OCRResult 列表；模型不可用或识别失败时返回空列表（不抛异常）
        """
        if not self._ensure_loaded():
            return []

        cache_key = self._cache_key(image) if use_cache else ""
        if cache_key:
            with self._cache_lock:
                if cache_key in self._cache:
                    self._cache.move_to_end(cache_key)
                    return list(self._cache[cache_key])

        img_input = self._to_ocr_input(image)
        if img_input is None:
            return []

        try:
            with self._run_lock:
                raw = self._run_ocr(img_input)
        except Exception as exc:  # noqa: BLE001
            _log.warning("OCR 识别失败: %s", exc)
            return []

        results = parse_ocr_output(raw)

        if min_confidence > 0:
            results = [r for r in results if r.confidence >= min_confidence]
        results.sort(key=lambda r: r.confidence, reverse=True)

        if cache_key:
            with self._cache_lock:
                self._cache[cache_key] = list(results)
                self._cache.move_to_end(cache_key)
                while len(self._cache) > _CACHE_MAX:
                    self._cache.popitem(last=False)

        return results

    # ── 辅助 ──

    @staticmethod
    def _to_ocr_input(image: Any) -> Any:
        """PIL Image → numpy array；路径 → str；其余原样透传。"""
        if isinstance(image, (str, Path)):
            return str(image)
        try:
            from PIL import Image as PILImage
        except ImportError:
            return image
        if isinstance(image, PILImage.Image):
            try:
                import numpy as np
            except ImportError:
                _log.warning("缺少 numpy，无法把 PIL 图片交给 OCR")
                return None
            return np.array(image.convert("RGB"))
        return image

    @staticmethod
    def _cache_key(image: Any) -> str:
        """内容哈希做缓存键；无法哈希时返回空串（表示不缓存）。"""
        if isinstance(image, (str, Path)):
            return f"path:{image}"
        try:
            from PIL import Image as PILImage

            if isinstance(image, PILImage.Image):
                digest = hashlib.blake2b(image.tobytes(), digest_size=16).hexdigest()
                return f"img:{image.size[0]}x{image.size[1]}:{digest}"
        except ImportError:
            pass
        try:
            return f"raw:{hashlib.blake2b(bytes(memoryview(image)), digest_size=16).hexdigest()}"
        except (TypeError, ValueError):
            return ""

    def clear_cache(self) -> None:
        with self._cache_lock:
            self._cache.clear()


def get_ocr_service() -> OCRService:
    """进程级 OCR 服务单例。"""
    global _instance
    if _instance is None:
        with _instance_lock:
            if _instance is None:
                _instance = OCRService()
    return _instance


def reset_ocr_service_for_tests() -> None:
    global _instance
    with _instance_lock:
        _instance = None
