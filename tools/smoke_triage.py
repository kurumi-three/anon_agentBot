# -*- coding: utf-8 -*-
"""冒烟：消息分诊(triage)在中文零样本下的表现。

不碰 app-config，直接强制走决策模型。每句话给出三组工具「需要」的概率与结论。
    venv\\Scripts\\python.exe -X utf8 tools\\smoke_triage.py
"""
from __future__ import annotations

import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# (句子, 期望需要的组)  期望是人的直觉，用来看零样本大致方向对不对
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

    engine = decision.get_engine()
    t0 = time.perf_counter()
    if not engine._ensure_loaded():
        print(f"[FAIL] 决策模型不可用: {engine.load_error}")
        sys.exit(1)
    print(f"[OK] 加载用时 {time.perf_counter() - t0:.1f}s")

    times = []
    hits = 0
    over = under = 0
    print()
    print(f"{'句子':<26}{'web':<7}{'screen':<8}{'work':<7}{'摘掉':<18}{'提示':<12}期望")
    for text, expected in CASES:
        t1 = time.perf_counter()
        answers = decision.decide(triage.build_state(text), triage.QUESTIONS, scene="smoke-triage", force=True)
        times.append((time.perf_counter() - t1) * 1000)
        if not answers:
            print(f"{text:<26}(无结果)")
            continue
        tr = triage.from_answers(answers)
        p = tr.probabilities
        kept = set(triage.TOOL_GROUPS) - set(tr.drop)
        # 命中：期望需要的组没有被摘掉
        ok = expected.issubset(kept)
        hits += ok
        over += len(set(tr.hint) - expected)     # 提示了不该提示的
        under += len(expected - kept)            # 摘掉了该保留的
        mark = "" if ok else "  ←摘错"
        print(
            f"{text:<26}{p.get('web', 0):<7.2f}{p.get('screen', 0):<8.2f}{p.get('workspace', 0):<7.2f}"
            f"{','.join(sorted(tr.drop)) or '-':<18}{','.join(sorted(tr.hint)) or '-':<12}"
            f"{','.join(sorted(expected)) or '-'}{mark}"
        )

    print()
    print(f"该保留的没被摘掉: {hits}/{len(CASES)}   误摘 {under} 次   误提示 {over} 次")
    print(f"耗时 中位 {statistics.median(times):.0f}ms 最大 {max(times):.0f}ms")
    print("DONE")


if __name__ == "__main__":
    main()
