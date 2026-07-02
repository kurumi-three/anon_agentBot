"""快速测试 Vision Watcher 功能

1. 测试截图
2. 测试 vision API 调用
3. 测试写入 context
"""

import sys
from pathlib import Path

# 添加项目根目录到 path
project_root = Path(__file__).parent.parent.parent
sys.path.insert(0, str(project_root))

from sidecar.vision_watcher.capture import ScreenCapture
from sidecar.vision_watcher.summarize import load_model_providers, find_vision_provider, generate_summary
from sidecar.vision_watcher.config import get_base_dir
import json
from datetime import datetime


def test_all():
    print("=" * 60)
    print("Vision Watcher 快速测试")
    print("=" * 60)

    # 1. 测试截图
    print("\n[1/3] 测试截图...")
    try:
        capturer = ScreenCapture()
        img = capturer.capture_primary_monitor()
        print(f"✓ 截图成功: {img.size[0]}x{img.size[1]}")

        img_resized = capturer.resize_for_api(img, max_size=512)
        print(f"✓ 调整大小: {img_resized.size[0]}x{img_resized.size[1]}")

        b64 = capturer.image_to_base64(img_resized, format="JPEG")
        print(f"✓ 编码为 base64: {len(b64)} 字符")
    except Exception as e:
        print(f"✗ 截图失败: {e}")
        return

    # 2. 测试 vision API
    print("\n[2/3] 测试 vision API...")
    try:
        providers = load_model_providers()
        print(f"✓ 加载模型配置: 找到 {len(providers)} 个 provider")

        provider = find_vision_provider(providers)
        print(f"✓ 选择 provider: {provider['name']} ({provider['model']})")

        print("  调用 vision API（可能需要几秒）...")
        summary = generate_summary(b64, provider)
        print(f"✓ 生成摘要: {summary}")
    except Exception as e:
        print(f"✗ vision API 调用失败: {e}")
        print("\n可能的原因：")
        print("- 没有配置支持 vision 的模型（需要 gpt-4o-mini 等）")
        print("- API key 无效或余额不足")
        print("- 网络连接问题")
        return

    # 3. 测试写入 context
    print("\n[3/3] 测试写入 context...")
    try:
        context_path = get_base_dir() / "vision-context.json"
        context_path.parent.mkdir(parents=True, exist_ok=True)

        data = {
            "capturedAt": datetime.utcnow().isoformat() + "Z",
            "summary": summary,
            "confidence": 0.8,
        }

        with open(context_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

        print(f"✓ 写入成功: {context_path}")
    except Exception as e:
        print(f"✗ 写入失败: {e}")
        return

    print("\n" + "=" * 60)
    print("✓ 所有测试通过！")
    print("=" * 60)
    print("\n下一步：")
    print("1. 在 Web UI「设置 → 隐私」开启「屏幕截图分析」")
    print("2. 运行: python -m sidecar.vision_watcher")
    print("3. 在聊天界面问 AI：\"我现在在做什么？\"")


if __name__ == "__main__":
    test_all()
