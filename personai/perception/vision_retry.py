"""Safe user-facing vision errors and bounded retry delays."""
import httpx


class VisionConfigurationError(ValueError):
    pass


def classify_vision_error(error: Exception) -> tuple[str, str]:
    current = error
    seen = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, httpx.HTTPStatusError):
            status = current.response.status_code
            if status in (400, 404, 413, 415, 422):
                return "configuration", f"HTTP {status}：请求被拒绝，请检查视觉模型、接口地址、图片支持和请求参数（设置 → 模型 → 屏幕感知）。"
            if status in (401, 403):
                return "authentication", f"HTTP {status}：认证或权限不足，请检查 API Key、账户权限和模型访问权限。"
            if status == 429:
                return "rate_limit", "HTTP 429：服务限流或额度不足，请检查配额并稍后重试。"
            return "server", f"HTTP {status}：视觉服务请求失败，稍后重试。"
        if isinstance(current, httpx.TimeoutException):
            return "timeout", "视觉服务请求超时，请检查网络及服务状态。"
        if isinstance(current, httpx.RequestError):
            return "network", "无法连接视觉服务，请检查网络、代理及接口地址。"
        if isinstance(current, VisionConfigurationError):
            return "configuration", "视觉模型未就绪：请检查所选模型是否存在并启用、地址/模型名/API Key 是否完整；未自动启用本地 OCR。"
        current = current.__cause__ or current.__context__
    # Do not persist response bodies, URLs, keys or base64 image contents.
    return "analysis", "屏幕采集或分析失败，请检查截图权限、模型响应格式及已启用的 OCR 服务。"


def vision_retry_delay(interval: float, failures: int, category: str) -> float:
    base = max(interval, 60.0 if category in ("configuration", "authentication") else 30.0)
    return min(max(interval, 600.0), base * 2 ** min(max(failures - 1, 0), 10))
