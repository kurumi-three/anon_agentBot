"""模型可见的定时任务工具：用户口头说「每天早上十点报一下 GitHub 热门」，
桌宠自己把这条定时任务建好。

三个工具：
  * list_scheduled_jobs  —— 看现在有哪些定时任务（只读，不要确认）
  * create_scheduled_job —— 新建一条（要确认：它会在你不在时自动跑）
  * remove_scheduled_job —— 删掉一条（要确认：删错了得重新说一遍）

动作沿用 scheduled_tasks 的四种：notify / diary / github_trending / task。
时间解析交给模型：提示词要求它把「每天早上十点」翻成 at="10:00"，
本层只做校验与收敛，不猜自然语言。

默认关闭（tools.schedule.enabled 缺省 false），关着时模型连 schema 都看不到。
"""
from __future__ import annotations
from personai.tools.capabilities import ToolCapabilities

from typing import Any, Optional

from personai.workspace import scheduled_tasks
from personai.common.log import get_logger
from .policy import load_schedule_config
from .types import ToolResult, ToolSpec

_log = get_logger("tools.schedule")

# 一次最多存这么多条，防止模型被绕着建一堆任务把用户轰炸
MAX_JOBS = 20


def _ok(text: str) -> ToolResult:
    return ToolResult(ok=True, content=text)


def _err(text: str) -> ToolResult:
    return ToolResult(ok=False, content="", error=text)


def describe_job(job: dict[str, Any]) -> str:
    """一条任务 → 人能读懂的一行（也是念给用户听的措辞）。"""
    schedule = job.get("schedule") or {}
    kind = str(schedule.get("kind"))
    if kind == "interval":
        when = f"每 {schedule.get('everyMinutes')} 分钟"
    elif kind == "weekly":
        try:
            day = scheduled_tasks.WEEKDAY_NAMES[int(schedule.get("weekday") or 0)]
        except (IndexError, TypeError, ValueError):
            day = "周一"
        when = f"每{day} {schedule.get('at')} "
    else:
        # 时间后留个空格：「每天 10:00 查…」念起来才不连成一串
        when = f"每天 {schedule.get('at')} "
    action = job.get("action") or {}
    kind = str(action.get("kind") or "")
    what = {
        "notify": f"提醒你「{action.get('title') or ''}」",
        "diary": "写今天的日记",
        "github_trending": "查 GitHub 热门项目",
        "github_study": "精读一个热门项目写学习笔记",
        "task": f"派活「{action.get('title') or ''}」",
    }.get(kind, kind)
    state = "" if job.get("enabled", True) else "（已停用）"
    return f"{when}{what}{state}"


def tool_list_scheduled_jobs(_args: dict[str, Any]) -> ToolResult:
    cfg = load_schedule_config()
    if not cfg.enabled:
        return _err("定时任务管理未开启（tools.schedule.enabled）")
    try:
        jobs = scheduled_tasks.load_jobs()
    except Exception as exc:  # noqa: BLE001
        return _err(f"读定时任务失败：{exc}")
    if not jobs:
        return _ok("现在没有任何定时任务。")
    lines = [
        f"{idx}. {describe_job(job)}｜名称：{job.get('name')}｜id：{job.get('id')}"
        for idx, job in enumerate(jobs, start=1)
    ]
    return _ok("当前的定时任务：\n" + "\n".join(lines))


def _build_action(args: dict[str, Any]) -> tuple[Optional[dict[str, Any]], str]:
    """按 action 类型挑出对应字段。返回 (action, 错误)。"""
    kind = str(args.get("action") or "").strip()
    if kind not in scheduled_tasks.ACTION_KINDS:
        allowed = " / ".join(scheduled_tasks.ACTION_KINDS)
        return None, f"action 只支持：{allowed}"

    if kind == "notify":
        title = str(args.get("title") or "").strip()
        if not title:
            return None, "提醒类任务要给 title（提醒你什么）"
        return {"kind": "notify", "title": title, "body": str(args.get("body") or "")}, ""

    if kind == "diary":
        return {"kind": "diary"}, ""

    if kind in ("github_trending", "github_study"):
        action: dict[str, Any] = {"kind": kind, "speak": True}
        for key, arg in (("days", "days"), ("minStars", "min_stars"), ("count", "count")):
            value = args.get(arg)
            if value is not None:
                action[key] = value
        language = str(args.get("language") or "").strip()
        if language:
            action["language"] = language
        return action, ""

    # task
    title = str(args.get("title") or "").strip()
    if not title:
        return None, "派活类任务要给 title（让帮手做什么）"
    return {
        "kind": "task",
        "title": title,
        "desc": str(args.get("body") or ""),
    }, ""


def tool_create_scheduled_job(args: dict[str, Any]) -> ToolResult:
    """新建一条定时任务。时间由模型翻成 at / every_minutes。"""
    cfg = load_schedule_config()
    if not cfg.enabled:
        return _err("定时任务管理未开启（tools.schedule.enabled）")

    try:
        existing = scheduled_tasks.load_jobs()
    except Exception:  # noqa: BLE001
        existing = []
    if len(existing) >= MAX_JOBS:
        return _err(f"定时任务已达上限 {MAX_JOBS} 条，先删掉几条再加")

    action, error = _build_action(args)
    if action is None:
        return _err(error)

    at = str(args.get("at") or "").strip()
    every = args.get("every_minutes")
    weekday = args.get("weekday")
    if at:
        if ":" not in at:
            return _err('at 要写成 "HH:MM"（例如 "10:00"）')
        if weekday is not None:
            try:
                day_index = int(weekday)
            except (TypeError, ValueError):
                return _err("weekday 要用 0-6 的整数（0=周一，6=周日）")
            if not 0 <= day_index <= 6:
                return _err("weekday 只能是 0-6（0=周一，6=周日）")
            schedule: dict[str, Any] = {
                "kind": "weekly",
                "at": at,
                "weekday": day_index,
            }
        else:
            schedule = {"kind": "daily", "at": at}
    elif every is not None:
        try:
            minutes = int(every)
        except (TypeError, ValueError):
            return _err("every_minutes 必须是整数分钟")
        schedule = {"kind": "interval", "everyMinutes": minutes}
    else:
        return _err("at（每天几点）或 every_minutes（每隔多少分钟）至少给一个")

    name = str(args.get("name") or "").strip()
    if not name:
        name = {
            "notify": str(action.get("title") or "提醒"),
            "diary": "每天写日记",
            "github_trending": "GitHub 热门速报",
            "github_study": "GitHub 项目精读",
            "task": str(action.get("title") or "定时派活"),
        }.get(str(action.get("kind")), "定时任务")

    try:
        job = scheduled_tasks.add_job(name, schedule, action)
    except Exception as exc:  # noqa: BLE001
        return _err(f"保存失败：{exc}")
    if job is None:
        return _err("任务参数不合法，没能建起来")

    _log.info("模型建了定时任务：%s（%s）", job["name"], describe_job(job))
    return _ok(f"好了，已经设成{describe_job(job)}。（名称：{job['name']}）")


def tool_remove_scheduled_job(args: dict[str, Any]) -> ToolResult:
    """删一条定时任务。给 job_id 或名称都行。"""
    cfg = load_schedule_config()
    if not cfg.enabled:
        return _err("定时任务管理未开启（tools.schedule.enabled）")

    target = str(args.get("job_id") or args.get("name") or "").strip()
    if not target:
        return _err("要给 job_id 或 name 指明删哪条")
    try:
        jobs = scheduled_tasks.load_jobs()
    except Exception as exc:  # noqa: BLE001
        return _err(f"读定时任务失败：{exc}")

    hit = next((job for job in jobs if str(job.get("id")) == target), None)
    if hit is None:
        matches = [
            job for job in jobs if target in str(job.get("name") or "")
        ]
        if len(matches) > 1:
            names = "、".join(str(job.get("name")) for job in matches)
            return _err(f"「{target}」匹配到多条（{names}），说得更具体些")
        hit = matches[0] if matches else None
    if hit is None:
        return _err(f"没找到叫「{target}」的定时任务")

    if not scheduled_tasks.remove_job(str(hit.get("id"))):
        return _err("删除失败")
    _log.info("模型删了定时任务：%s", hit.get("name"))
    return _ok(f"已经删掉「{hit.get('name')}」（原本是{describe_job(hit)}）。")


_CREATE_PARAMS = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "enum": list(scheduled_tasks.ACTION_KINDS),
            "description": (
                "做什么：notify=发提醒通知；diary=写日记；"
                "github_trending=查 GitHub 热门项目；task=派活给帮手"
            ),
        },
        "at": {
            "type": "string",
            "description": '几点，24 小时制 "HH:MM"。把「早上十点」翻成 "10:00"、「晚上八点半」翻成 "20:30"',
        },
        "weekday": {
            "type": "integer",
            "description": (
                "只在每周某天跑：0=周一 1=周二 2=周三 3=周四 4=周五 5=周六 6=周日。"
                "「每周一」= 0，配合 at 一起给。不给则是每天"
            ),
        },
        "every_minutes": {
            "type": "integer",
            "description": "每隔多少分钟跑一次（与 at 二选一）。「每两小时」= 120",
        },
        "name": {"type": "string", "description": "任务名，不给会自动起"},
        "title": {
            "type": "string",
            "description": "notify 时是提醒标题；task 时是让帮手做的事",
        },
        "body": {"type": "string", "description": "补充说明（可选）"},
        "language": {
            "type": "string",
            "description": "github_trending 专用：只看某语言，如 python / rust",
        },
        "days": {
            "type": "integer",
            "description": "github_trending 专用：看最近几天新建的项目，默认 7",
        },
        "min_stars": {
            "type": "integer",
            "description": "github_trending 专用：星数门槛，默认 50",
        },
        "count": {
            "type": "integer",
            "description": "github_trending 专用：报几个，默认 5",
        },
    },
    "required": ["action"],
    "additionalProperties": False,
}


def tool_study_trending_project(args: dict[str, Any]) -> ToolResult:
    """立刻精读一个热门项目（不等定时）。指定 repo 就读它，否则自动挑一个。"""
    cfg = load_schedule_config()
    if not cfg.enabled:
        return _err("定时任务管理未开启（tools.schedule.enabled）")

    from personai.learning import github_study
    from .registry import tool_models

    try:
        complete = tool_models().complete_chat
    except Exception as exc:  # noqa: BLE001 — 模型服务未就绪/已停止
        return _err(f"模型服务不可用：{exc}")

    repo_name = str(args.get("repo") or "").strip()
    if repo_name:
        if "/" not in repo_name:
            return _err('repo 要写成 "owner/name" 的形式')
        target = {
            "fullName": repo_name,
            "url": f"https://github.com/{repo_name}",
            "stars": 0,
            "language": "",
            "description": "",
        }
        note, error = github_study.study_repo(target, complete=complete)
        if error:
            return _err(error)
        path = github_study.save_note(target, note)
        studied = github_study.load_studied()
        github_study.save_studied(studied + [repo_name])
    else:
        result = github_study.run_daily_study(
            complete=complete,
            days=int(args.get("days") or 7),
            min_stars=int(args.get("min_stars") or 50),
            language=str(args.get("language") or ""),
        )
        if result.get("error"):
            return _err(str(result["error"]))
        target = result.get("repo") or {}
        note = str(result.get("note") or "")
        path = result.get("path")

    takeaways = github_study.extract_takeaways(note)
    summary = f"读完了 {target.get('fullName')}。\n\n{note}"
    receipts: list[dict[str, Any]] = []
    if path is not None:
        summary += f"\n\n（笔记已存进知识库：{getattr(path, 'name', path)}）"
        # 收据由回读刚写入的笔记得到；笔记不在当前工具工作区内就不登记。
        from personai.agent.artifacts import receipt_for_written_file

        receipt = receipt_for_written_file(path)
        receipts = [receipt] if receipt else []
    _ = takeaways
    return ToolResult(ok=True, content=summary, artifacts=receipts)


def maybe_register_schedule_tools(registry: Any) -> None:
    """仅当 tools.schedule.enabled 时注册；默认关闭、零暴露。"""
    try:
        if not load_schedule_config().enabled:
            return
    except Exception:  # noqa: BLE001 — 配置损坏视同关闭
        return

    registry.register(
        ToolSpec(capabilities=ToolCapabilities(data=('schedule.read',)),
            name="list_scheduled_jobs",
            description="看当前有哪些定时任务（几点做什么）。用户问「我设了什么定时任务」时用。",
            parameters={"type": "object", "properties": {}, "additionalProperties": False},
            handler=tool_list_scheduled_jobs,
            risk="low",
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(data=('schedule.write',)),
            name="create_scheduled_job",
            description=(
                "新建一条定时任务，让你在指定时间自动做事。"
                "用户说「每天早上十点报一下 GitHub 热门」「每两小时提醒我喝水」"
                "「每周一精读一个项目」这类话时用它。"
                "时间必须由你翻成 24 小时制：at=\"10:00\"、"
                "每周某天再加 weekday（0=周一…6=周日）、"
                "或用 every_minutes=120 表示每隔多久。"
                "建好后会告诉用户设成了什么，不要重复建同样的任务。"
            ),
            parameters=_CREATE_PARAMS,
            handler=tool_create_scheduled_job,
            requires_confirmation=True,
            risk="medium",
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(data=('knowledge.write',), network=True),
            name="study_trending_project",
            description=(
                "精读一个 GitHub 项目并写成学习笔记存进知识库。"
                "笔记视角是「这个项目有什么能借鉴到 personAi」。"
                "用户说「精读一下今天最火的项目」「学习一下 owner/name 这个项目」"
                "时用它。不给 repo 就自动从最近热门里挑一个没读过的。"
                "会抓 README、语言构成、目录结构，比较慢（十几秒到几十秒），"
                "调用前先告诉用户你去读了。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "repo": {
                        "type": "string",
                        "description": '指定项目，写成 "owner/name"；不给则自动挑',
                    },
                    "language": {
                        "type": "string",
                        "description": "自动挑选时限定语言，如 python / rust",
                    },
                    "days": {"type": "integer", "description": "自动挑选时看最近几天，默认 7"},
                    "min_stars": {"type": "integer", "description": "自动挑选时星数门槛，默认 50"},
                },
                "additionalProperties": False,
            },
            handler=tool_study_trending_project,
            requires_confirmation=True, risk="medium",
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(data=('schedule.write',)),
            name="remove_scheduled_job",
            description=(
                "删掉一条定时任务。用户说「别再每天报 GitHub 了」「取消喝水提醒」时用。"
                "可以给 job_id，也可以给任务名的一部分。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "job_id": {"type": "string", "description": "任务 id"},
                    "name": {"type": "string", "description": "任务名（可以是一部分）"},
                },
                "additionalProperties": False,
            },
            handler=tool_remove_scheduled_job,
            requires_confirmation=True,
            risk="medium",
        ),
        replace=True,
    )
