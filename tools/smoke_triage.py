# -*- coding: utf-8 -*-
"""Inspect registry-driven advice without executing any tools.

Explicit manual check: loads the local model (may download weights), ignores
the enabled switch, and respects decision.log. Does not call the chat provider.
    venv\\Scripts\\python.exe -X utf8 tools\\smoke_triage.py
"""
from __future__ import annotations

import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Historical group labels are kept only for exp_triage.py's offline baseline.
# Runtime advice derives its questions from the registry, not these labels.
CASES: list[tuple[str, set[str]]] = [
    ("今天天气怎么样", {"web"}),
    ("帮我查一下 Python 3.14 有什么新特性", {"web"}),
    ("最近有什么好看的电影", {"web"}),
    ("英伟达现在股价多少", {"web"}),
    ("我现在在干嘛", {"screen"}),
    ("屏幕上这个是什么游戏", {"screen"}),
    ("你看我这局打得怎么样", {"screen"}),
    ("帮我看看这段代码为什么报错", {"workspace"}),
    ("我刚才改了哪些文件", {"workspace"}),
    ("这个项目的入口在哪", {"workspace"}),
    ("你好呀", set()),
    ("我今天好累", set()),
    ("讲个笑话", set()),
    ("你叫什么名字", set()),
    ("帮我把明天早上八点的提醒设一下", set()),
    ("1+1 等于几", set()),
    ("给我写一首关于秋天的诗", set()),
    ("记住我喜欢喝美式", set()),
    ("你觉得我该学 Rust 还是 Go", set()),
    ("把刚才那个网页再打开看看", {"web"}),
]


def main() -> None:
    from personai import decision, triage
    from personai.tools.registry import get_default_registry

    registry = get_default_registry()
    questions = triage.build_questions(registry)
    if not questions:
        print("[SKIP] 工具目录为空、缺描述或超过本地建议预算；主模型仍保留全部工具。")
        return
    print(f"评估 {len(questions['tool']['criteria']) - 1} 个工具（只给建议，不执行工具、不隐藏工具）。")
    times = []
    for text, _historical_groups in CASES:
        start = time.perf_counter()
        answers = decision.decide(triage.build_state(text), questions,
                                  scene="smoke-capability-advice-v2", force=True)
        elapsed = (time.perf_counter() - start) * 1000
        times.append(elapsed)
        if not isinstance(answers, dict):
            print(f"{text}: 本地模型不可用/无有效结果，保留完整工具表")
            continue
        result = triage.from_answers(answers, questions)
        print(f"{text}: 推荐 {', '.join(result.recommended) or '无'} ({elapsed:.0f}ms)")
        print("  分数:", {name: round(score, 3) for name, score in result.probabilities.items()})
    if times:
        print(f"耗时中位 {statistics.median(times):.0f}ms，最大 {max(times):.0f}ms（可能包含冷加载）")
    print("这是建议与耗时观察，不是准确率或授权测试。")


if __name__ == "__main__":
    main()
