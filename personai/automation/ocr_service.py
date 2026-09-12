"""OCR 文字识别服务（PaddleOCR，兼容 2.x / 3.x）。

懒加载模型、缓存结果、输出结构化文本 + 边界框。

为什么要兼容两代 API：PaddleOCR 3.x 移除了 2.x 的 `use_angle_cls` / `show_log` /
`use_gpu` 构造参数，`ocr()` 也不再吃 `cls=`，返回结构从
`[[[bbox], (text, conf)], ...]` 变成 `[{"rec_texts": [...], "rec_scores": [...],
"rec_polys": [...]}]`。这里两种都探测、两种都解析，装哪个版本都能跑。
"""
from __future__ import annotations

import hashlib
import inspect
from collections import OrderedDict
from pathlib import Path
from typing import Any, Optional

from ..log import get_logger
from .types import OCRResult

_log = get_logger("automation.ocr_service")

_instance: Optional["OCRService"] = None

# 缓存帧数上限：识别结果按图片内容哈希缓存，避免同一画面反复推理
_CACHE_MAX = 10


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
    """解析 3.x 的 dict 结构（rec_texts / rec_scores / rec_polys）。"""
    out: list[OCRResult] = []
    pages = raw if isinstance(raw, list) else [raw]
    for page in pages:
        # 3.x 的元素可能是 dict，也可能是带 .json / .res 的结果对象
        data = page
        if not isinstance(data, dict):
            for attr in ("res", "json"):
                candidate = getattr(page, attr, None)
                if isinstance(candidate, dict):
                    data = candidate
                    break
        if not isinstance(data, dict):
            continue
        # 有的版本把内容再包一层 {"res": {...}}
        if "rec_texts" not in data and isinstance(data.get("res"), dict):
            data = data["res"]

        texts = data.get("rec_texts")
        if not isinstance(texts, list):
            continue
        scores = data.get("rec_scores") or []
        polys = data.get("rec_polys")
        if not isinstance(polys, list) or not polys:
            polys = data.get("dt_polys") or []

        for idx, text in enumerate(texts):
            value = str(text or "").strip()
            if not value:
                continue
            try:
                conf = float(scores[idx])
            except (IndexError, TypeError, ValueError):
                conf = 0.0
            bbox = (0, 0, 0, 0)
            if idx < len(polys):
                parsed = _bbox_from_points(polys[idx])
                if parsed is not None:
                    bbox = parsed
            out.append(OCRResult(text=value, confidence=conf, bbox=bbox))
    return out


def _parse_v2_result(raw: Any) -> list[OCRResult]:
    """解析 2.x 的嵌套列表结构 [[[bbox], (text, conf)], ...]。

    3.x 的 OCRResult 对象既不是 list 也不是「line[0]/line[1]」结构；
    若误入此函数，必须安静返回空，绝不能 KeyError 把上层打崩。
    """
    out: list[OCRResult] = []
    if not isinstance(raw, list) or not raw:
        return out
    # 2.x 外层按图片分页，单图取第一页；若第一页根本不是 list，多半是 3.x 对象
    first = raw[0]
    if not isinstance(first, list):
        return out
    lines = first
    for line in lines:
        if not isinstance(line, (list, tuple)) or len(line) < 2:
            continue
        try:
            points, payload = line[0], line[1]
            text = str(payload[0] or "").strip()
            conf = float(payload[1])
        except (TypeError, ValueError, IndexError, KeyError):
            continue
        if not text:
            continue
        bbox = _bbox_from_points(points) or (0, 0, 0, 0)
        out.append(OCRResult(text=text, confidence=conf, bbox=bbox))
    return out


class OCRService:
    """OCR 服务（懒加载；下载大小由安装版本及所选模型决定）。"""

    def __init__(self) -> None:
        self._ocr: Any = None
        self._load_failed = False  # 失败后不反复重试（避免每帧都卡在加载上）
        self._cache: "OrderedDict[str, list[OCRResult]]" = OrderedDict()

    # ── 模型加载 ──

    def _ensure_loaded(self) -> bool:
        if self._ocr is not None:
            return True
        if self._load_failed:
            return False

        try:
            from paddleocr import PaddleOCR
        except ImportError as exc:
            _log.warning("PaddleOCR 未安装，OCR 能力不可用: %s", exc)
            self._load_failed = True
            return False

        # 只传当前版本真正接受的参数：3.x 已移除 use_angle_cls/show_log/use_gpu。
        # 注意 3.x 的 __init__ 末尾是 **kwargs，很多开关（如 enable_mkldnn）并不出现在
        # 形参表里而是被 kwargs 吞掉——所以「接受」= 显式形参 或 存在 **kwargs。
        accepted: set[str] = set()
        takes_var_kwargs = False
        try:
            sig = inspect.signature(PaddleOCR.__init__)
            accepted = set(sig.parameters)
            takes_var_kwargs = any(
                p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
        except (TypeError, ValueError):
            pass

        def accepts(name: str) -> bool:
            return name in accepted or takes_var_kwargs

        kwargs: dict[str, Any] = {}
        if accepts("lang"):
            kwargs["lang"] = "ch"  # 中英混合
        # galgame 文字基本水平，方向分类相关的模型可全关：省掉两次模型加载与推理
        if "use_angle_cls" in accepted:  # 仅 2.x 有，且不能靠 **kwargs 猜
            kwargs["use_angle_cls"] = False
        if "use_textline_orientation" in accepted:
            kwargs["use_textline_orientation"] = False
        if "use_doc_orientation_classify" in accepted:
            kwargs["use_doc_orientation_classify"] = False
        if "use_doc_unwarping" in accepted:
            kwargs["use_doc_unwarping"] = False
        if "show_log" in accepted:
            kwargs["show_log"] = False
        if "use_gpu" in accepted:
            kwargs["use_gpu"] = False
        # 必须关 oneDNN：paddlepaddle 3.3 + PaddleOCR 3.7 的默认 oneDNN 路径在
        # 检测模型上抛 "ConvertPirAttribute2RuntimeAttribute not support
        # [pir::ArrayAttribute<pir::DoubleAttribute>]"，整个识别直接失败。
        # 关掉后走普通 CPU 后端，实测可正常识别（本来就是秒级轮询，速度够用）。
        if accepts("enable_mkldnn"):
            kwargs["enable_mkldnn"] = False
        # 留出 CPU 给桌宠和游戏；影响单次 OCR 延迟，不代表整个进程只有两线程。
        if accepts("cpu_threads"):
            kwargs["cpu_threads"] = 2

        try:
            _log.info("加载 PaddleOCR 模型（首次会下载模型文件）...")
            self._ocr = PaddleOCR(**kwargs)
            _log.info("PaddleOCR 就绪")
            return True
        except Exception as exc:  # noqa: BLE001
            _log.warning("PaddleOCR 加载失败，OCR 能力降级为不可用: %s", exc)
            self._load_failed = True
            self._ocr = None
            return False

    @property
    def load_failed(self) -> bool:
        return self._load_failed

    # ── 识别 ──

    def _run_ocr(self, img_input: Any) -> Any:
        """调用底层 OCR，屏蔽 2.x/3.x 的方法差异。"""
        # 3.x 推荐 predict()；2.x 只有 ocr()
        predict = getattr(self._ocr, "predict", None)
        if callable(predict):
            try:
                return predict(img_input)
            except Exception as exc:  # noqa: BLE001
                _log.debug("predict() 失败，回退 ocr(): %s", exc)

        ocr_fn = getattr(self._ocr, "ocr", None)
        if not callable(ocr_fn):
            raise RuntimeError("PaddleOCR 实例既无 predict 也无 ocr 方法")
        try:
            accepted = set(inspect.signature(ocr_fn).parameters)
        except (TypeError, ValueError):
            accepted = set()
        if "cls" in accepted:
            return ocr_fn(img_input, cls=False)
        return ocr_fn(img_input)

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
        if cache_key and cache_key in self._cache:
            self._cache.move_to_end(cache_key)
            return self._cache[cache_key]

        img_input = self._to_ocr_input(image)
        if img_input is None:
            return []

        try:
            raw = self._run_ocr(img_input)
        except Exception as exc:  # noqa: BLE001
            _log.warning("OCR 识别失败: %s", exc)
            return []

        results = _parse_v3_result(raw)
        if not results:
            results = _parse_v2_result(raw)

        if min_confidence > 0:
            results = [r for r in results if r.confidence >= min_confidence]
        results.sort(key=lambda r: r.confidence, reverse=True)

        if cache_key:
            self._cache[cache_key] = results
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
        self._cache.clear()


def get_ocr_service() -> OCRService:
    """进程级 OCR 服务单例。"""
    global _instance
    if _instance is None:
        _instance = OCRService()
    return _instance


def reset_ocr_service_for_tests() -> None:
    global _instance
    _instance = None
