# -*- coding: utf-8 -*-
"""实验：分诊问法 × 检查点 对比。用法：
    venv\\Scripts\\python.exe -X utf8 tools\\exp_triage.py <multilingual|english|typed-decisions>
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.smoke_triage import CASES  # noqa: E402

VARIANTS = {
    "noul-v1(现)": {
        "web": {"type": "noul", "instructions": "回答这句话需要上网搜索或打开网页获取最新、外部的信息吗？"},
        "screen": {"type": "noul", "instructions": "这句话在问用户当前屏幕上、正在玩或正在看的内容吗？"},
        "workspace": {"type": "noul", "instructions": "这句话在问用户当前项目里的代码、文件或最近的改动吗？"},
    },
    "noul-v2(短)": {
        "web": {"type": "noul", "instructions": "需要联网查询"},
        "screen": {"type": "noul", "instructions": "需要看用户的屏幕"},
        "workspace": {"type": "noul", "instructions": "需要看用户的项目文件或代码"},
    },
    "noul-en": {
        "web": {"type": "noul", "instructions": "Answering this requires searching the web or fetching a web page for current or external information."},
        "screen": {"type": "noul", "instructions": "The user is asking about what is currently on their screen, or the game/video they are watching or playing."},
        "workspace": {"type": "noul", "instructions": "The user is asking about the code, files, or recent changes in their current project."},
    },
    "choice-zh": {
        "need": {
            "type": "choice",
            "instructions": "回答用户这句话，桌宠最需要哪一类能力？",
            "criteria": {
                "web": "联网搜索或打开网页，获取最新的、外部的信息",
                "screen": "查看用户当前屏幕、正在玩的游戏或正在看的内容",
                "workspace": "查看用户当前项目里的代码、文件或最近改动",
                "none": "都不需要，直接聊天回答即可",
            },
        },
    },
    "choice-en": {
        "need": {
            "type": "choice",
            "instructions": "Which capability does the assistant most need to answer this message?",
            "criteria": {
                "web": "search the web or open a page for current or external information",
                "screen": "look at the user's current screen, game, or what they are watching",
                "workspace": "look at code, files, or recent changes in the user's project",
                "none": "none, just reply in conversation",
            },
        },
    },
}

STATE_KEYS = {
    "zh": lambda t: {"用户这句话": t},
    "en": lambda t: {"user_message": t},
}


def main() -> None:
    import laya

    name = sys.argv[1] if len(sys.argv) > 1 else "multilingual"
    sub = {"english": None, "multilingual": "multilingual", "typed-decisions": "typed-decisions"}[name]
    t0 = time.perf_counter()
    agent = laya.load("convaiinnovations/laya", subfolder=sub)
    print(f"[{name}] 加载 {time.perf_counter() - t0:.0f}s device={agent.device}")

    for vname, questions in VARIANTS.items():
        for skey, mk in STATE_KEYS.items():
            keep_ok = 0
            hint_wrong = 0
            drop_wrong = 0
            for text, expected in CASES:
                ans = agent.predict(mk(text), questions)["answers"]
                if "need" in questions:
                    probs = ans["need"]["probabilities"]
                    p = {g: probs.get(g, 0.0) for g in ("web", "screen", "workspace")}
                    top = ans["need"]["choice"]
                    conf = ans["need"]["confidence"]
                    drop = {g for g in p if p[g] < 0.15}
                    hint = {top} if top != "none" and conf > 0.6 else set()
                else:
                    p = {g: ans[g]["noul"] for g in ("web", "screen", "workspace")}
                    drop = {g for g in p if p[g] < 0.25}
                    hint = {g for g in p if p[g] > 0.75}
                kept = {"web", "screen", "workspace"} - drop
                if expected.issubset(kept):
                    keep_ok += 1
                drop_wrong += len(expected - kept)
                hint_wrong += len(hint - expected)
            print(
                f"  {vname:<14} state={skey}  保留正确 {keep_ok:>2}/{len(CASES)}  "
                f"误摘 {drop_wrong:>2}  误提示 {hint_wrong:>2}"
            )
    print("DONE")


if __name__ == "__main__":
    main()
