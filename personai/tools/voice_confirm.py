"""语音确认：把「要不要给桌宠开这个能力」问出口，再把用户的口头回答判成是/否。

纯逻辑，不依赖 Qt —— chat_panel 负责念(TTS)与听(ASR)的编排，这里只管
「问什么」和「听到的这句算同意还是拒绝」，方便单测覆盖各种口语说法。

安全默认：判不出来就返回 None，上层按「拒绝」处理。宁可少开一次能力，
也不能把「不用了」错听成同意。

强确认（口令复述）：一开口就收不回来的动作（开能力、控界面、装插件），
以及本轮读到过注入内容时的所有敏感工具，光答「可以」不够——要跟念一串
随机数字。数字由 interactionId 派生，不落盘、不跨会话复用；判错就重问，
重问到超时即按拒绝处理。
"""
from __future__ import annotations

import hashlib
import re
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

# —— 强确认口令 ——

_PASSPHRASE_LEN = 3
_ZH_DIGITS = ("零", "一", "二", "三", "四", "五", "六", "七", "八", "九")

# 本地 ASR 对孤立数字常听成同音字或口语说法，这些都算对。
_DIGIT_CHARS = {
    "0": 0, "零": 0, "〇": 0, "洞": 0,
    "1": 1, "一": 1, "幺": 1, "壹": 1,
    "2": 2, "二": 2, "两": 2, "贰": 2,
    "3": 3, "三": 3, "叁": 3,
    "4": 4, "四": 4, "肆": 4,
    "5": 5, "五": 5, "伍": 5,
    "6": 6, "六": 6, "陆": 6, "溜": 6,
    "7": 7, "七": 7, "柒": 7, "拐": 7,
    "8": 8, "八": 8, "捌": 8,
    "9": 9, "九": 9, "玖": 9, "勾": 9,
}

# 「七百三十九」这种整读也要认，否则用户按直觉念反而被判错。
_HUNDRED_RE = re.compile(
    r"([零一二三四五六七八九〇两])百([零一二三四五六七八九〇两])?十?([零一二三四五六七八九〇两])?"
)

_STRONG_ASK = "为了确认是你本人，请跟我念：{words}。"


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
    value = _strip_noise(raw)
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


def _strip_noise(text: str) -> str:
    value = text
    for ch in "，。！？、,.!?~… \t\n":
        value = value.replace(ch, "")
    return value


def _interaction_id(interaction: Any) -> str:
    if not isinstance(interaction, dict):
        return ""
    return str(interaction.get("interactionId") or interaction.get("id") or "")


def requires_passphrase(interaction: Any) -> bool:
    """这个确认要不要跟念数字。

    工具可以自己声明（开能力/控界面/装插件），本轮读到过注入内容时也会强制。
    """
    if not isinstance(interaction, dict):
        return False
    if interaction.get("strongConfirm") is True:
        return True
    return bool(str(interaction.get("reason") or "").strip())


def passphrase_for(interaction: Any) -> tuple[int, ...]:
    """按 interactionId 派生本次口令。

    不存状态：问的时候算一次、判的时候再算一次，中间不用维护挂起表，
    也不会因为进程重启/会话切换而把旧口令错配到新确认上。
    """
    seed = _interaction_id(interaction)
    digest = hashlib.sha256(seed.encode("utf-8")).digest()
    return tuple(byte % 10 for byte in digest[:_PASSPHRASE_LEN])


def passphrase_words(interaction: Any) -> str:
    """念给用户听的形式：「七、三、九」。"""
    return "、".join(_ZH_DIGITS[d] for d in passphrase_for(interaction))


def _digits_of(value: str) -> tuple[int, ...]:
    return tuple(_DIGIT_CHARS[ch] for ch in value if ch in _DIGIT_CHARS)


def _hundred_form(value: str) -> Optional[tuple[int, ...]]:
    match = _HUNDRED_RE.search(value)
    if not match:
        return None
    hundreds = _DIGIT_CHARS[match.group(1)]
    tens = _DIGIT_CHARS[match.group(2)] if match.group(2) else 0
    units = _DIGIT_CHARS[match.group(3)] if match.group(3) else 0
    return (hundreds, tens, units)


def parse_passphrase_reply(text: str, expected: tuple[int, ...]) -> Optional[bool]:
    """口令判定：True 念对、False 明确拒绝、None 没听清。

    念对 = 口令数字连续出现在这句话里。允许前后有别的字（「好的七三九」
    「我念七三九」），但顺序不能乱、不能缺——所以随便一句家常话碰不出来。
    """
    expected = tuple(expected)
    value = _strip_noise(str(text or "").lower())
    if not value or not expected:
        return None
    # 否定优先：「不行」永远是否定，哪怕后面跟着数字
    for marker in _NEGATIVE_MARKERS:
        if marker in value:
            return False
    hundred = _hundred_form(value)
    if hundred is not None:
        return True if hundred == expected else None
    digits = _digits_of(value)
    if not digits:
        return None
    span = len(expected)
    for start in range(len(digits) - span + 1):
        if digits[start:start + span] == expected:
            return True
    return None


def _question_body(interaction: dict[str, Any]) -> str:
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

    if name == "save_document":
        filename = str(args.get("filename") or "").strip()
        tail = f"「{filename}」" if filename else ""
        return f"我把内容存成新文档{tail}，放进工作区的 deliverables 文件夹，可以吗？"

    title = str(interaction.get("message") or interaction.get("title") or "").strip()
    label = str(action.get("label") or "").strip()
    if label:
        return f"我想执行{label}，可以吗？"
    if name:
        return f"我想执行 {name}，可以吗？"
    return title or "我想执行一个需要你同意的操作，可以吗？"


def build_confirm_question(interaction: dict[str, Any], *, passphrase: bool = True) -> str:
    """按待确认的工具调用生成一句能念出来的问题。

    passphrase=False 用于按钮确认：点击发生在本机界面上，不需要跟念数字。
    """
    interaction = interaction if isinstance(interaction, dict) else {}
    question = _question_body(interaction)

    # 工具按本次参数写的确认正文（例如命令原文、工作目录）：按钮确认时原样附上，
    # 用户点之前要看得到授权的是什么（0009）。语音太长念不了，不附。
    detail = str(interaction.get("detail") or "").strip()
    if detail and not passphrase:
        question = f"{question}\n{detail}"

    # 升格确认（本轮读到过注入尝试）：先把理由说清楚，再问要不要做。
    # 不解释原因的话，用户会觉得「刚才没问现在怎么突然问了」。
    reason = str(interaction.get("reason") or "").strip()
    if reason:
        question = f"{reason}{question}"

    # 来源、检测结果与输出去向，按钮确认时一并显示在问题下方；不新增确认。
    # 语音问题要念出来，这几句太长，只在按钮确认时附上。
    notes = interaction.get("notes")
    if not passphrase and isinstance(notes, list):
        lines = [str(note).strip() for note in notes if str(note).strip()]
        if lines:
            question = question + "\n" + "\n".join(lines)

    # 强确认：光答「可以」不够，要跟念数字，证明是本人当场同意。
    if passphrase and requires_passphrase(interaction):
        question = f"{question}{_STRONG_ASK.format(words=passphrase_words(interaction))}"
    return question


def approval_from_reply(
    text: str, interaction: Any = None, *, voice: bool = True
) -> Optional[dict[str, str]]:
    """把一句回答转成 run_tool_loop 认识的审批结果；None = 还没听懂。

    voice=False（用户是打字回答的）不做口令校验：打字本身就证明人在场，
    没有「环境音被误判成同意」的问题，再逼着敲数字只是徒增摩擦。
    """
    if voice and requires_passphrase(interaction):
        verdict = parse_passphrase_reply(text, passphrase_for(interaction))
        if verdict is True:
            return {"decision": "approve", "content": f"用户念对了确认口令：{text.strip()}"}
        if verdict is False:
            return {"decision": "reject", "content": f"用户口头拒绝：{text.strip()}"}
        return None

    verdict = parse_confirm_reply(text)
    if verdict is None:
        return None
    if verdict:
        return {"decision": "approve", "content": f"用户口头同意：{text.strip()}"}
    return {"decision": "reject", "content": f"用户口头拒绝：{text.strip()}"}


def rejected(reason: str) -> dict[str, str]:
    """统一的拒绝结果（超时 / 听不清 / 语音不可用都走它）。"""
    return {"decision": "reject", "content": reason}
