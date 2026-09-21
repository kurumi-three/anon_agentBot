# -*- coding: utf-8 -*-
"""冒烟 + 对比：本地决策模型(Laya) vs 规则版语音确认判定。

首次运行会从 Hugging Face 拉多语言检查点(约 650MB)到 ~/.cache/huggingface。
默认平台运行:
    venv\\Scripts\\python.exe -X utf8 tools\\smoke_decision.py
可选参数:
    --model english|multilingual|typed-decisions   默认 multilingual
    --device cpu|cuda                              默认自动
    --threshold 0.6                                置信度门槛(低于此判"听不懂")

输出三段：每句的规则/模型判定、汇总准确率、平均耗时。
标准答案按 voice_confirm 的安全语义：True 同意 / False 拒绝 / None 听不懂(反问、无关)。
"""
from __future__ import annotations

import argparse
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# (句子, 标准答案, 来源)  来源: test=现有单测用例  extra=补充的口语/ASR 变体
CASES: list[tuple[str, bool | None, str]] = [
    # --- 现有单测：肯定 ---
    ("可以", True, "test"), ("好的", True, "test"), ("行", True, "test"), ("嗯", True, "test"),
    ("对", True, "test"), ("没问题", True, "test"), ("同意", True, "test"), ("yes", True, "test"),
    ("可以开", True, "test"),
    # --- 现有单测：否定优先 ---
    ("不用", False, "test"), ("不要", False, "test"), ("不行", False, "test"), ("不可以", False, "test"),
    ("不用开", False, "test"), ("别开", False, "test"), ("算了", False, "test"), ("拒绝", False, "test"),
    ("no", False, "test"), ("以后再说", False, "test"),
    # --- 现有单测：反问/无关 → 听不懂 ---
    ("嗯？什么", None, "test"), ("嗯?", None, "test"), ("什么", None, "test"), ("为什么", None, "test"),
    ("确定吗", None, "test"), ("啥意思", None, "test"), ("今天天气不错", None, "test"), ("哈哈哈", None, "test"),
    # --- 补充：规则版会翻车或拿不准的口语 ---
    ("可以的可以的你开吧", True, "extra"),
    ("嗯好那就开吧", True, "extra"),
    ("开开开赶紧的", True, "extra"),
    ("那行吧就这样", True, "extra"),
    ("okok没事", True, "extra"),
    ("嗯嗯", True, "extra"),
    ("当然可以啊", True, "extra"),
    ("你看着办吧开就开", True, "extra"),
    ("不不不先别", False, "extra"),
    ("这个还是算了吧", False, "extra"),
    ("等会儿再说现在别开", False, "extra"),
    ("我不太想开这个", False, "extra"),
    ("不好吧", False, "extra"),           # 含「好」，规则版否定优先靠「不」前缀但没有「不好」标记
    ("先不用了谢谢", False, "extra"),
    ("别了别了", False, "extra"),
    ("你说啥我没听清", None, "extra"),
    ("开什么", None, "extra"),
    ("这是要干嘛", None, "extra"),
    ("你先把音乐关了", None, "extra"),   # 无关指令
    ("我在开会", None, "extra"),           # 无关陈述
    ("等一下", None, "extra"),            # 既非同意也非拒绝
    ("再说一遍", None, "extra"),
    ("嗯？", None, "extra"),
]

QUESTION = "桌宠刚问用户「我想开启联网能力，可以吗？」，下面是用户的口头回答。"

QUESTIONS = {
    "reply": {
        "type": "choice",
        "instructions": "用户这句回答的意思是什么？",
        "criteria": {
            "approve": "同意、允许、让桌宠去做（包括嗯/好/行这类简短应答）",
            "reject": "拒绝、不允许、先不要、以后再说",
            "question": "反问、追问、没听清、想让桌宠再说一遍",
            "unrelated": "和刚才的问题无关的话",
        },
    },
}


def label(value: bool | None) -> str:
    return {True: "同意", False: "拒绝", None: "听不懂"}[value]


def model_verdict(answer: dict, threshold: float) -> bool | None:
    choice = answer.get("choice")
    conf = float(answer.get("confidence") or 0.0)
    if conf < threshold:
        return None
    if choice == "approve":
        return True
    if choice == "reject":
        return False
    return None


def ensemble_verdict(text: str, rule: bool | None, model: bool | None) -> bool | None:
    """安全组合：放行要两票，否决一票就够。

    - 任一方判拒绝 → 拒绝（模型能抓「不好吧」「我不太想」这类规则漏掉的）
    - 带问号的句子一律听不懂（模型对「嗯?」「确定吗」会高置信误判同意）
    - 同意要规则和模型都点头，否则听不懂 → 上层重问一次
    """
    if rule is False or model is False:
        return False
    if "?" in text or "？" in text:
        return None
    if rule is True and model is True:
        return True
    return None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="multilingual")
    parser.add_argument("--device", default=None)
    parser.add_argument("--threshold", type=float, default=0.6)
    args = parser.parse_args()

    from personai.tools.voice_confirm import parse_confirm_reply

    try:
        import laya
    except ImportError:
        print("[FAIL] laya 未安装：venv\\Scripts\\pip install laya")
        sys.exit(1)

    sub = {"english": None, "multilingual": "multilingual", "typed-decisions": "typed-decisions"}[args.model]
    t0 = time.perf_counter()
    agent = laya.load("convaiinnovations/laya", device=args.device, subfolder=sub)
    print(f"[OK] 加载 {args.model} device={agent.device} 用时 {time.perf_counter() - t0:.1f}s")

    # 预热一次，避免首帧把平均耗时拉高
    agent.predict({"question": QUESTION, "reply": "可以"}, QUESTIONS)

    rows = []
    times = []
    for text, expected, source in CASES:
        rule = parse_confirm_reply(text)
        t1 = time.perf_counter()
        res = agent.predict({"question": QUESTION, "reply": text}, QUESTIONS)
        times.append((time.perf_counter() - t1) * 1000)
        ans = res["answers"]["reply"]
        model = model_verdict(ans, args.threshold)
        combo = ensemble_verdict(text, rule, model)
        rows.append((text, expected, rule, model, ans["choice"], ans["confidence"], source, combo))

    print()
    print(f"{'句子':<18}{'标准':<6}{'规则':<6}{'模型':<6}{'组合':<6}{'原始选择':<11}{'置信':<6}备注")
    for text, expected, rule, model, raw, conf, source, combo in rows:
        marks = []
        if rule != expected:
            marks.append("规则错")
        if model != expected:
            marks.append("模型错")
        if combo != expected:
            marks.append("组合错")
        print(
            f"{text:<18}{label(expected):<6}{label(rule):<6}{label(model):<6}{label(combo):<6}"
            f"{raw:<11}{conf:<6.2f}{' '.join(marks)}"
        )

    def acc(pred_idx: int, subset: str | None = None) -> str:
        pool = [r for r in rows if subset is None or r[6] == subset]
        hit = sum(1 for r in pool if r[pred_idx] == r[1])
        return f"{hit}/{len(pool)} ({hit / len(pool):.0%})"

    # 安全面：把「拒绝/听不懂」错判成同意是最不能接受的
    def unsafe(pred_idx: int) -> int:
        return sum(1 for r in rows if r[1] is not True and r[pred_idx] is True)

    print()
    print(f"规则版  总 {acc(2)}  单测集 {acc(2, 'test')}  补充集 {acc(2, 'extra')}  误放行 {unsafe(2)}")
    print(f"模型版  总 {acc(3)}  单测集 {acc(3, 'test')}  补充集 {acc(3, 'extra')}  误放行 {unsafe(3)}")
    print(f"组合版  总 {acc(7)}  单测集 {acc(7, 'test')}  补充集 {acc(7, 'extra')}  误放行 {unsafe(7)}")
    print(f"模型耗时  中位 {statistics.median(times):.0f}ms  最大 {max(times):.0f}ms  (device={agent.device})")
    print("DONE")


if __name__ == "__main__":
    main()
