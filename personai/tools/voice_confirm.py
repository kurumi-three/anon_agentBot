"""语音确认：把「要不要给桌宠开这个能力」问出口，再把用户的口头回答判成是/否。

纯逻辑，不依赖 Qt —— chat_panel 负责念(TTS)与听(ASR)的编排，这里只管
「问什么」和「听到的这句算同意还是拒绝」，方便单测覆盖各种口语说法。

安全默认：判不出来就返回 None，上层按「拒绝」处理。宁可少开一次能力，
也不能把「不用了」错听成同意。
"""
from __future__ import annotations

from typing import Any, Optional

# 先判否定：中文里「不可以」「不用开」都包含肯定词，顺序反了就会把拒绝听成同意。
_NEGATIVE_MARKERS = (
    "不用",
    "不要",
    "不行",
    "不可以",
    "不许",
    "不准",
    "不开",
    "不必",
    "别开",
    "别",
    "算了",
    "拒绝",
    "取消",
    "先不",
    "暂时不",
    "以后再",
    "下次",
    "no",
    "nope",
    "don't",
    "stop",
)

# 明确的同意：出现即可放行。
_AFFIRMATIVE_MARKERS = (
    "可以",
    "好的",
    "好啊",
    "好吧",
    "打开",
    "开启",
    "开吧",
    "开了",
    "同意",
    "确认",
    "允许",
    "批准",
    "准了",
    "没问题",
    "当然",
    "是的",
    "yes",
    "yeah",
    "okay",
    "ok",
    "sure",
    "go ahead",
)

# 语气词/单字应答：「嗯」「对」「好」既可能是同意，也可能是「嗯？什么」这种反问。
# 只有整句就是它（很短、且不含疑问词）时才算同意，否则宁可判成听不懂。
_WEAK_AFFIRMATIVE_MARKERS = (
    "嗯",
    "恩",
    "对",
    "是",
    "好",
    "行",
    "开",
)
_WEAK_MAX_LEN = 4

# 疑问词：用户在反问而不是答应，一律按听不懂处理，让上层再问一遍。
_QUESTION_MARKERS = (
    "什么",
    "啥",
    "怎么",
    "为什么",
    "为啥",
    "哪",
    "吗",
    "呢",
    "谁",
    "干嘛",
    "确定",
    "真的",
    "what",
    "why",
    "how",
)


def parse_confirm_reply(text: str) -> Optional[bool]:
    """把口头回答判成 True(同意)/False(拒绝)/None(听不明白)。

    判定顺序有意为之：
      1. 否定优先 —— 「不可以」「不用开」都含肯定子串，顺序反了会把拒绝听成同意；
      2. 明确肯定；
      3. 疑问 —— 「嗯？什么」这类反问必须判成听不懂，绝不能当同意；
      4. 单字语气词 —— 仅当整句就是它时才算同意。
    """
    raw = str(text or "").strip().lower()
    if not raw:
        return None
    # 去掉标点空白，ASR 的逗号句号不该影响匹配（问号本身另做疑问判断）
    has_question_mark = "?" in raw or "？" in raw
    value = raw
    for ch in "，。！？、,.!?~… \t\n":
        value = value.replace(ch, "")
    if not value:
        return None

    for marker in _NEGATIVE_MARKERS:
        if marker in value:
            return False
    for marker in _AFFIRMATIVE_MARKERS:
        if marker in value:
            return True

    # 反问 / 追问：没听懂，让上层重问，绝不默认放行
    if has_question_mark or any(q in value for q in _QUESTION_MARKERS):
        return None

    if len(value) <= _WEAK_MAX_LEN:
        for marker in _WEAK_AFFIRMATIVE_MARKERS:
            if marker in value:
                return True
    return None


def build_confirm_question(interaction: dict[str, Any]) -> str:
    """按待确认的工具调用生成一句能念出来的问题。"""
    action = interaction.get("action") if isinstance(interaction, dict) else None
    action = action if isinstance(action, dict) else {}
    name = str(action.get("name") or interaction.get("name") or "").strip()
    args = action.get("arguments")
    args = args if isinstance(args, dict) else {}

    if name == "set_capability":
        from .policy import capability_label

        capability = str(args.get("capability") or "").strip()
        label = capability_label(capability) or capability or "某项能力"
        raw_enabled = args.get("enabled")
        opening = raw_enabled is True or str(raw_enabled).strip().lower() in (
            "true",
            "1",
            "yes",
            "on",
        )
        verb = "开启" if opening else "关闭"
        return f"我想{verb}{label}，可以吗？"

    if name == "learn_skill":
        skill = str(args.get("name") or "").strip() or "一个新技能"
        return f"我想学会『{skill}』，学完会记进我的知识库，可以吗？"

    if name == "import_study_material":
        from pathlib import Path

        raw = str(args.get("path") or "").strip().strip('"').strip("'")
        target = Path(raw).name if raw else "这些资料"
        subject = str(args.get("subject") or "").strip()
        where = f"放进{subject}那一科" if subject else "放进学习库"
        return f"我把「{target}」转成笔记{where}，可以吗？"

    if name == "create_scheduled_job":
        at = str(args.get("at") or "").strip()
        every = args.get("every_minutes")
        weekday = args.get("weekday")
        if at and weekday is not None:
            from personai.workspace import scheduled_tasks

            try:
                day = scheduled_tasks.WEEKDAY_NAMES[int(weekday)]
            except (IndexError, TypeError, ValueError):
                day = "周一"
            when = f"每{day} {at} "
        elif at:
            when = f"每天 {at} "
        else:
            when = f"每 {every} 分钟" if every else "定时"
        what = {
            "notify": "提醒你一声",
            "diary": "写日记",
            "github_trending": "查 GitHub 热门项目",
            "github_study": "精读一个热门项目写学习笔记",
            "task": "派活给帮手",
        }.get(str(args.get("action") or ""), "做这件事")
        return f"那我设成{when}{what}，可以吗？"

    if name == "remove_scheduled_job":
        target = str(args.get("name") or args.get("job_id") or "").strip()
        tail = f"「{target}」" if target else "那条定时任务"
        return f"我把{tail}删掉，可以吗？"

    title = str(interaction.get("message") or interaction.get("title") or "").strip()
    if name:
        return f"我想执行 {name}，可以吗？"
    return title or "我想执行一个需要你同意的操作，可以吗？"


def approval_from_reply(text: str) -> Optional[dict[str, str]]:
    """把一句口头回答转成 run_tool_loop 认识的审批结果；None = 还没听懂。"""
    verdict = parse_confirm_reply(text)
    if verdict is None:
        return None
    if verdict:
        return {"decision": "approve", "content": f"用户口头同意：{text.strip()}"}
    return {"decision": "reject", "content": f"用户口头拒绝：{text.strip()}"}


def rejected(reason: str) -> dict[str, str]:
    """统一的拒绝结果（超时 / 听不清 / 语音不可用都走它）。"""
    return {"decision": "reject", "content": reason}
