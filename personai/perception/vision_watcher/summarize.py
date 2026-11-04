"""视觉摘要生成模块

调用 vision model 分析截图并生成文本摘要
"""

import json
from typing import Any, Optional

import httpx

from personai.perception.vision_watcher.config import get_base_dir


def load_model_providers() -> list[dict[str, Any]]:
    """加载 model-providers.json，并把 DPAPI 里的 apiKey 灌回来。

    磁盘上的 JSON 故意不存明文密钥（见 personai.common.settings_store）。
    以前这里只 json.load，结果每轮都判定「缺 apiKey」→ 误走本地 OCR →
    启动时加载本地 OCR 模型，把桌宠卡死。密钥只进返回的 dict，不写日志。
    """
    config_path = get_base_dir() / "model-providers.json"

    if not config_path.exists():
        raise FileNotFoundError(
            "未找到模型配置。请先在 UI 的「设置 → 模型」添加支持 vision 的模型（如 gpt-4o-mini）。"
        )

    try:
        from personai.common.settings_store import load_provider_settings

        return [dict(p) for p in load_provider_settings().providers]
    except Exception:
        # sidecar 独立跑、或密钥库不可用时退回明文 JSON（通常没有 apiKey）
        pass

    with open(config_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        return []
    return [dict(p) for p in data if isinstance(p, dict)]


def find_vision_provider(
    providers: list[dict[str, Any]], provider_id: Optional[str] = None
) -> dict[str, Any]:
    """
    找到用于 vision 的 provider

    Args:
        providers: 所有 providers
        provider_id: 指定的 provider ID（可选）

    Returns:
        选中的 provider
    """
    enabled = [p for p in providers if p.get("enabled", False)]

    if not enabled:
        raise ValueError("没有启用的模型。请在「设置 → 模型」启用至少一个模型。")

    # 如果指定了 provider_id，使用它
    if provider_id:
        for p in enabled:
            if p.get("id") == provider_id:
                return p
        raise ValueError(f"未找到 ID 为 {provider_id} 的 provider")

    # 否则使用第一个启用的
    return enabled[0]


def provider_missing_fields(provider: dict[str, Any]) -> list[str]:
    """返回该 provider 缺哪些必填字段（齐了则空列表）。

    调用方据此**提前**判断 vision 能不能用:光靠 find_vision_provider
    只能确认「配置存在且启用」,缺 apiKey 的 provider 一样会被返回,
    等到 generate_summary 才炸——那时调用方往往已经错过降级时机。
    """
    missing = []
    if not str(provider.get("baseUrl") or "").strip():
        missing.append("baseUrl")
    if not str(provider.get("apiKey") or "").strip():
        missing.append("apiKey")
    if not str(provider.get("model") or "").strip():
        missing.append("model")
    return missing


def generate_summary(base64_image: str, provider: dict[str, Any]) -> str:
    """
    调用 vision model 生成屏幕内容摘要

    Args:
        base64_image: 图片的 base64 编码
        provider: 模型配置

    Returns:
        文本摘要
    """
    missing = provider_missing_fields(provider)
    if missing:
        raise ValueError(f"Provider 缺少 {', '.join(missing)}")
    base_url = str(provider.get("baseUrl") or "").rstrip("/")
    api_key = str(provider.get("apiKey") or "")
    model = str(provider.get("model") or "")

    # 构建 OpenAI 格式的请求
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }

    payload = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": (
                            "简要描述这张屏幕截图的内容（50 字以内）。"
                            "重点说明：用户正在做什么、看什么软件/网页、是否在工作/娱乐。"
                            "如果看到代码编辑器或 Unity 等开发工具，说明正在开发什么。"
                        ),
                    },
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{base64_image}"},
                    },
                ],
            }
        ],
        "max_tokens": 150,
        "temperature": 0.3,
    }

    try:
        from personai.metrics import usage as usage_log

        timer = usage_log.CallTimer()
    except Exception:  # noqa: BLE001
        usage_log = None
        timer = None

    try:
        response = httpx.post(
            f"{base_url}/chat/completions", headers=headers, json=payload, timeout=30
        )

        response.raise_for_status()
        data = response.json()

        # 提取回复内容
        content = data["choices"][0]["message"]["content"]
        if usage_log is not None:
            # 同进程服务里记录;独立进程跑时这条数据进不了主库,但不能因此中断摘要
            try:
                usage_log.record_call(
                    data.get("usage"), messages=payload["messages"], output_text=str(content),
                    provider_id=str(provider.get("id") or ""),
                    provider_name=str(provider.get("name") or ""), model=model, source="vision",
                    latency_ms=timer.elapsed_ms() if timer else None,
                )
            except Exception:  # noqa: BLE001
                pass
        return content.strip()

    except httpx.HTTPError as e:
        raise RuntimeError(f"API 调用失败: {e}")
    except (KeyError, IndexError, TypeError) as e:
        raise RuntimeError(f"API 响应格式错误: {e}")


def test_summarize():
    """测试摘要生成（使用一个 1x1 像素的测试图片）"""
    import base64

    # 1x1 红色像素的 PNG
    test_image = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg=="

    print("[Test] 加载模型配置...")
    providers = load_model_providers()
    print(f"[Test] 找到 {len(providers)} 个 provider")

    provider = find_vision_provider(providers)
    print(f"[Test] 使用 provider: {provider['name']} ({provider['model']})")

    print("[Test] 调用 vision API...")
    try:
        summary = generate_summary(test_image, provider)
        print(f"[Test] 摘要: {summary}")
    except Exception as e:
        print(f"[Test] 失败: {e}")


if __name__ == "__main__":
    test_summarize()
