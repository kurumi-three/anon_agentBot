"""Vision Watcher 主程序

后台运行，定期截图并生成视觉摘要，写入 .personai/vision-context.json
"""

import json
import sys
import time
from datetime import datetime
from pathlib import Path

from .capture import ScreenCapture
from .config import get_base_dir, load_config
from .summarize import find_vision_provider, generate_summary, load_model_providers


def write_context(summary: str, confidence: float = 0.8) -> None:
    """写入视觉上下文到 .personai/vision-context.json"""
    context_path = get_base_dir() / "vision-context.json"
    context_path.parent.mkdir(parents=True, exist_ok=True)

    data = {
        "capturedAt": datetime.utcnow().isoformat() + "Z",
        "summary": summary,
        "confidence": confidence,
    }

    with open(context_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

    print(f"[{datetime.now().strftime('%H:%M:%S')}] 已更新视觉上下文")


def main_loop():
    """主循环：定期截图 + 分析 + 写入"""
    print("[VisionWatcher] 启动中...")

    # 加载配置
    config = load_config()
    vision_config = config["vision_watcher"]

    if not vision_config["enabled"]:
        print("[VisionWatcher] 未启用，退出")
        print("提示：在 .personai/sidecar-config.json 中设置 vision_watcher.enabled = true")
        return

    interval = vision_config["interval_seconds"]
    threshold = vision_config["min_change_threshold"]
    provider_id = vision_config.get("vision_provider_id")

    print(f"[VisionWatcher] 配置: 间隔 {interval}s, 变化阈值 {threshold}")

    # 加载模型配置
    try:
        providers = load_model_providers()
        provider = find_vision_provider(providers, provider_id)
        print(f"[VisionWatcher] 使用模型: {provider['name']} ({provider['model']})")
    except Exception as e:
        print(f"[VisionWatcher] 模型配置错误: {e}")
        return

    # 初始化截图器
    capturer = ScreenCapture()

    print(f"[VisionWatcher] 开始监控屏幕（每 {interval} 秒）...")
    print("[VisionWatcher] 按 Ctrl+C 停止")

    try:
        while True:
            try:
                # 截图
                base64_image, has_change = capturer.capture_and_encode(
                    max_size=1024, threshold=threshold
                )

                if not has_change:
                    print(
                        f"[{datetime.now().strftime('%H:%M:%S')}] 屏幕内容无变化，跳过分析"
                    )
                    time.sleep(interval)
                    continue

                # 调用 vision model 生成摘要
                print(f"[{datetime.now().strftime('%H:%M:%S')}] 检测到屏幕变化，分析中...")
                summary = generate_summary(base64_image, provider)

                # 写入上下文
                write_context(summary)
                print(f"[{datetime.now().strftime('%H:%M:%S')}] 摘要: {summary}")

            except KeyboardInterrupt:
                raise
            except Exception as e:
                print(f"[{datetime.now().strftime('%H:%M:%S')}] 错误: {e}")

            time.sleep(interval)

    except KeyboardInterrupt:
        print("\n[VisionWatcher] 已停止")


if __name__ == "__main__":
    main_loop()
