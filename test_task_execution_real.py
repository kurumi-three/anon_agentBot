#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证 task_execution 在真实学习场景的表现。

只跑一个中等难度真题，看：
1. 帮手是否能完整执行任务（不被 2-4 句约束打断）
2. 资料帮手是否主动多次查询（换词再查）
3. 任务输出是否正确传递
4. 最终答案是否正确
"""
import sys
import time
from pathlib import Path

# 添加项目路径
sys.path.insert(0, str(Path(__file__).parent))

from personai import task_execution
from personai.pack_loader import load_all_packs
from personai.log import get_logger

_log = get_logger("test_real")

# 中等难度真题（教材里有切线斜率的知识点）
QUESTION = "已知函数 y = x² - 3x - 3 在某点处的切线平行于直线 y = x，求该点坐标"


def main():
    print("=" * 70)
    print(" task_execution 真实场景验证")
    print("=" * 70)
    print(f"\n问题: {QUESTION}\n")

    # 加载帮手定义
    packs = load_all_packs()
    members_map = {}
    for p in packs:
        for m in p.get("members", []):
            members_map[m["name"]] = m

    participants = []
    for name in ["资料帮手", "通用帮手", "执行帮手"]:
        if name in members_map:
            participants.append(members_map[name])
        else:
            print(f"警告: 找不到帮手 {name}")

    if len(participants) < 3:
        print("错误: 帮手定义不全")
        sys.exit(1)

    print("开始执行（3 个帮手顺序执行任务）...\n")
    start = time.time()

    try:
        handle = task_execution.run_task_execution(
            user_query=QUESTION,
            main_pet_name="桌宠",
            members=participants,
            on_task_start=lambda m: print(f"[{m['name']}] 开始任务"),
            on_task_end=lambda m, r: print(f"[{m['name']}] 完成: {len(r.text)} 字"),
            on_summary=lambda s: print(f"\n[汇总] {len(s)} 字\n"),
        )

        # 等待后台线程完成
        while handle.is_alive():
            time.sleep(0.5)

        result = handle.result()
        elapsed = time.time() - start

        print("=" * 70)
        print(f"状态: {result.status}")
        print(f"耗时: {elapsed:.1f}s")
        print(f"输出: {len(result.text)} 字")
        print("=" * 70)
        print("\n最终输出:\n")
        print(result.text)
        print("\n" + "=" * 70)

        # 验证答案（正确答案是 (2, -5)）
        text_lower = result.text.lower()
        has_answer = (
            "(2," in result.text or
            "2,-5" in result.text or
            "（2," in result.text or
            "x=2" in text_lower
        )

        if has_answer:
            print("\n✓ 验证通过: 输出包含正确答案坐标 (2, -5)")
        else:
            print("\n✗ 验证失败: 输出不包含预期答案")
            print("   （预期答案: 点 (2, -5)）")

    except Exception as exc:
        _log.error("测试失败", exc_info=True)
        print(f"\n✗ 异常: {exc}")
        sys.exit(1)


if __name__ == "__main__":
    main()
