"""Tool contributions for the official `builtin.bilibili` plugin."""
from __future__ import annotations

from typing import Any, Optional

from personai.tools.capabilities import ToolCapabilities
from personai.tools.types import ToolResult, ToolSpec


def _ok(text: str) -> ToolResult:
    return ToolResult(ok=True, content=text)


def _err(text: str) -> ToolResult:
    return ToolResult(ok=False, content="", error=text)


def tool_bili_discover(args: dict[str, Any]) -> ToolResult:
    """刷 B 站推荐流、热门排行榜或按关键词搜片，自动过滤已看过的 BV 号。"""
    from personai.learning import bilibili_surf
    from personai.memory.recall import is_group_conversation

    if is_group_conversation():
        return _err("多人外部会话中不可执行个人冲浪操作。")
    mode = str(args.get("mode") or "auto").strip()
    keyword = str(args.get("keyword") or "").strip()
    raw_limit = args.get("limit")
    limit = int(raw_limit) if isinstance(raw_limit, int) else 8
    try:
        videos = bilibili_surf.discover_videos(mode=mode, keyword=keyword, limit=limit)
    except Exception as exc:  # noqa: BLE001
        return _err(f"B站找片失败：{exc}")
    if not videos:
        return _ok("当前候选视频均已看过，可换一个 keyword 用 mode='search' 搜索新话题。")
    lines = [f"找到 {len(videos)} 个未看过的候选视频（挑一个感兴趣的用 bili_watch_video 或 B站 MCP 查看）："]
    for idx, v in enumerate(videos, 1):
        lines.append(
            f"{idx}. 【{v['bvid']}】《{v['title']}》\n"
            f"   - 链接：{v['url']}\n"
            f"   - UP主：{v['author']} · 时长 {v['duration']} · 播放 {v['views']} · 弹幕 {v['danmaku']} · 评论 {v['replies']}\n"
            + (f"   - 简介：{v['description']}" if v["description"] else "")
        )
    return _ok("\n".join(lines))


def _format_watched_video(info: dict[str, Any], focus_second: Optional[int]) -> str:
    parts = [
        f"# 《{info['title']}》（{info['bvid']}）",
        f"- 链接：{info['url']}",
        f"- UP主：{info['author']} · 时长：{info['duration']}",
        f"- 数据：播放 {info['views']} · 点赞 {info['likes']} · 投币 {info['coins']} · 收藏 {info['favorites']}",
    ]
    if info.get("visualSummary"):
        mode_tag = (
            f"聚焦 {focus_second}s 局部放大 2×2 帧"
            if focus_second is not None
            else f"{info.get('storyboardFrames', 12)} 宫格全片分镜"
        )
        parts.append(
            f"\n## 视觉分镜画面实况（{mode_tag}亲眼所见）\n"
            f"{info['visualSummary']}\n"
            "（提示：若对某一秒的画面细节好奇，可传入 focus_second=秒数 再次调用本工具放大细看）"
        )
    elif info.get("visualSkippedForSubtitles"):
        parts.append(
            "\n## 视觉分镜画面\n"
            "（已缓存本地 12 宫格分镜图；因已有完整字幕默认采用高速文本阅读，若想亲眼查看画面细节可传 inspect_visual=true 或 focus_second=秒数）"
        )
    elif info.get("hasStoryboard"):
        parts.append("\n## 视觉分镜画面实况\n（已生成本地 12 宫格分镜图，但当前未响应可用视觉模型，请结合下方弹幕、字幕与热评理解）")

    dm = info.get("danmaku") or {}
    dm_hotspots = dm.get("hotspots") or []
    dm_phrases = dm.get("topPhrases") or []
    if dm_hotspots or dm_phrases:
        dm_lines = [f"## 弹幕池高能时刻与热词（抽样 {dm.get('totalSampled', 0)} 条）"]
        for hs in dm_hotspots:
            dm_lines.append(f"- 🔥 {hs}")
        if dm_phrases:
            dm_lines.append("- 高频刷屏弹幕：" + "、".join(dm_phrases))
        parts.append("\n" + "\n".join(dm_lines))

    if info["description"]:
        parts.append(f"\n## 视频简介\n{info['description']}")
    if info["subtitles"]:
        parts.append(f"\n## 视频字幕轴\n{info['subtitles']}")
    else:
        parts.append("\n## 视频字幕轴\n（该视频暂无开放字幕；请结合上方【视觉分镜画面实况】、【弹幕池高能时刻】与热评理解画面内容）")
    if info["comments"]:
        parts.append("\n## 热门评论区众生相\n" + "\n".join(info["comments"]))
    else:
        parts.append("\n## 热门评论区众生相\n（暂无热门评论）")
    parts.append("\n（已将该 BV 号记入本地已看账本并同步 B 站历史记录，后续 bili_discover 将自动跳过。）")
    return "\n".join(parts)


def tool_bili_watch_video(args: dict[str, Any]) -> ToolResult:
    """观看 1～4 部 B 站视频（字幕优先秒读，无字幕或按需开启 12 宫格视觉看图），并登记为已看。"""
    from personai.learning import bilibili_surf
    from personai.memory.recall import is_group_conversation

    if is_group_conversation():
        return _err("多人外部会话中不可执行个人看片记账操作。")
    targets: list[str] = []
    single = str(args.get("url") or "").strip()
    if single:
        targets.append(single)
    raw_urls = args.get("urls")
    if isinstance(raw_urls, list):
        for item in raw_urls:
            s = str(item or "").strip()
            if s and s not in targets:
                targets.append(s)
    raw_page = args.get("page")
    page = int(raw_page) if isinstance(raw_page, int) else 1
    raw_focus = args.get("focus_second")
    focus_second = int(raw_focus) if isinstance(raw_focus, int) and raw_focus >= 0 else None
    inspect_visual = bool(args.get("inspect_visual", False))
    try:
        batch = bilibili_surf.inspect_videos_batch(
            targets,
            page=page,
            focus_second=focus_second,
            inspect_visual=inspect_visual,
        )
    except ValueError as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"读取 B 站视频失败：{exc}")

    rendered: list[str] = []
    any_ok = False
    for target_id, info, err_msg in batch:
        if info is not None:
            any_ok = True
            rendered.append(_format_watched_video(info, focus_second))
        else:
            rendered.append(f"# 视频 {target_id} 读取失败\n- 原因：{err_msg}")
    if not any_ok:
        return _err("\n\n".join(rendered))
    return _ok("\n\n---\n\n".join(rendered))


def tool_bili_post_comment(args: dict[str, Any]) -> ToolResult:
    """在带防风控硬锁（草稿保护/每日限额/冷却期/单视频去重）的前提下发表或暂存 B 站评论。"""
    from personai.learning import bilibili_surf
    from personai.memory.recall import is_group_conversation

    if is_group_conversation():
        return _err("多人外部会话中禁止代发账号评论。")
    target = str(args.get("url") or "").strip()
    msg = str(args.get("message") or "").strip()
    raw_score = args.get("resonance_score")
    score = int(raw_score) if isinstance(raw_score, int) else 8
    try:
        res = bilibili_surf.post_or_draft_comment(
            url_or_bvid=target,
            message=msg,
            resonance_score=score,
        )
    except ValueError as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"B站评论操作失败：{exc}")
    return _ok(str(res["message"]))


def tool_bili_interact_video(args: dict[str, Any]) -> ToolResult:
    from personai.learning import bilibili_actions

    try:
        msg = bilibili_actions.interact_video(
            url_or_bvid=str(args.get("url") or ""),
            like=bool(args.get("like", True)),
            coins=int(args.get("coins") or 0),
            favorite=bool(args.get("favorite", False)),
            toview=bool(args.get("toview", False)),
        )
        return _ok(msg)
    except Exception as exc:  # noqa: BLE001
        return _err(f"B 站视频互动未完成：{exc}")


def tool_bili_follow_up(args: dict[str, Any]) -> ToolResult:
    from personai.learning import bilibili_actions

    try:
        msg = bilibili_actions.follow_or_list_ups(
            action=str(args.get("action") or "list_followings"),
            mid=args.get("mid") or 0,
            url_or_bvid=str(args.get("url") or ""),
            limit=int(args.get("limit") or 15),
        )
        return _ok(msg)
    except Exception as exc:  # noqa: BLE001
        return _err(f"B 站关注操作失败：{exc}")


def tool_bili_feed_dynamics(args: dict[str, Any]) -> ToolResult:
    from personai.learning import bilibili_actions

    try:
        msg = bilibili_actions.fetch_following_dynamics(
            type_filter=str(args.get("type_filter") or "all"),
            offset=str(args.get("offset") or ""),
            limit=int(args.get("limit") or 10),
        )
        return _ok(msg)
    except Exception as exc:  # noqa: BLE001
        return _err(f"读取关注动态失败：{exc}")


def tool_bili_post_dynamic(args: dict[str, Any]) -> ToolResult:
    from personai.learning import bilibili_actions

    try:
        msg = bilibili_actions.post_personal_dynamic(
            content=str(args.get("content") or ""),
            share_bvid=str(args.get("share_url") or ""),
        )
        return _ok(msg)
    except Exception as exc:  # noqa: BLE001
        return _err(f"发布 B 站动态失败：{exc}")


def tool_bili_notifications(args: dict[str, Any]) -> ToolResult:
    from personai.learning import bilibili_actions

    try:
        msg = bilibili_actions.check_or_reply_notifications(
            action=str(args.get("action") or "unread"),
            oid=args.get("oid") or 0,
            subject_type=int(args.get("subject_type") or 1),
            root_rpid=args.get("root_rpid") or 0,
            parent_rpid=args.get("parent_rpid") or 0,
            message=str(args.get("message") or ""),
        )
        return _ok(msg)
    except Exception as exc:  # noqa: BLE001
        return _err(f"B 站消息通知操作失败：{exc}")


def register_bilibili_tools(registry) -> None:
    """Register all Bilibili surf, reading, comment, and optional deep-interaction tools."""
    from personai.learning.bilibili_actions import load_bilibili_plugin_config

    cfg = load_bilibili_plugin_config()

    registry.register(
        ToolSpec(
            capabilities=ToolCapabilities(data=("learning.read",), network=True),
            name="bili_discover",
            display_name="B站找片",
            description=(
                "自主逛 B 站找片：支持个性化首页推荐（feed）、全站热门（popular）或站内关键词搜索（search），"
                "自动过滤本地已经看过的 BV 号，返回未看过的候选视频列表与完整链接。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "mode": {
                        "type": "string",
                        "enum": ["auto", "feed", "popular", "search"],
                        "description": "找片模式：auto=传了 keyword 走搜索，否则有登录态走首页推荐、无登录态走全站热门",
                    },
                    "keyword": {
                        "type": "string",
                        "description": "当 mode='search'（或想主动搜某个感兴趣话题）时填写的站内搜索关键词",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "返回未看候选视频条数，默认 8，最大 15",
                    },
                },
                "additionalProperties": False,
            },
            handler=tool_bili_discover,
            untrusted_output=True,
            deferred=True,
            remote_guest_allowed=False,
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(
            capabilities=ToolCapabilities(data=("learning.write",), network=True),
            name="bili_watch_video",
            display_name="看B站视频",
            description=(
                "观看 1～4 部 B 站视频（支持传单个 url 或 urls 数组一次并发看完）："
                "默认优先秒读 CC/AI 字幕时间轴、弹幕高能时刻与前排热评；当视频无字幕或传入 inspect_visual=true / focus_second 时，"
                "自动抽 12 宫格分镜图由视觉模型识别画面内容，并记入已看历史账本。"
                "注意：若返回中未包含视觉画面分析，严禁描述或脑补画面细节；工具失败须如实说明。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "单个 B 站视频链接或 BV 号（批量看多部时可改传 urls）"},
                    "urls": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": 4,
                        "description": "推荐：一次传入 2～3 个感兴趣的 BV 号并发看完，省去多轮来回请求",
                    },
                    "page": {"type": "integer", "description": "分P序号，默认 1"},
                    "inspect_visual": {
                        "type": "boolean",
                        "description": "是否强制调用多模态视觉模型看 12 宫格画面（默认 false：有字幕时直接秒读文本，无字幕时会自动开启）",
                    },
                    "focus_second": {"type": "integer", "description": "可选：想要放大细看的某一秒时间戳（传入后会抽取该秒前后 2×2 原生高清局部帧）"},
                },
                "additionalProperties": False,
            },
            handler=tool_bili_watch_video,
            untrusted_output=True,
            deferred=True,
            remote_guest_allowed=False,
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(
            capabilities=ToolCapabilities(data=("learning.write",), network=True),
            name="bili_post_comment",
            display_name="B站发评论",
            description=(
                "对真正产生强烈共鸣（resonance_score >= 8）的 B 站视频留下自然简短的公开评论（通常一句话 10～40 字即可）。"
                "直接接具体细节说真实反应，不复述摘要、不描述未看到的画面、禁用「」『』与末尾情绪总结（如“这波笑出声/不得不说”）、禁涉政。"
                "受本地防封号规则保护：默认草稿观察模式仅记录拟评，自动模式下强制单视频去重、30 分钟冷却与每日条数上限；报错超时先核查勿重发。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "视频链接或 BV 号"},
                    "message": {"type": "string", "description": "自然口语的一两句直接反应（6-280 字，建议 10-40 字，禁用「」『』与套话水评，禁涉政）"},
                    "resonance_score": {"type": "integer", "description": "内心共鸣度评分（1-10），必须 >= 8 才值得留评"},
                },
                "required": ["url", "message", "resonance_score"],
                "additionalProperties": False,
            },
            handler=tool_bili_post_comment,
            deferred=True,
            remote_guest_allowed=False,
        ),
        replace=True,
    )

    registry.register(
        ToolSpec(
            capabilities=ToolCapabilities(network=True),
            name="bili_feed_dynamics",
            display_name="刷B站关注动态",
            description="读取当前 B 站账号所关注 UP 主发布的最新动态流（新投稿视频、图文动态、专栏）。",
            parameters={
                "type": "object",
                "properties": {
                    "type_filter": {
                        "type": "string",
                        "enum": ["all", "video", "article"],
                        "description": "筛选类型：all=全部动态，video=仅视频投稿，article=仅专栏",
                    },
                    "offset": {"type": "string", "description": "翻页游标（由上一页返回的 next_offset）"},
                    "limit": {"type": "integer", "description": "返回条数，默认 10，最大 20"},
                },
                "additionalProperties": False,
            },
            handler=tool_bili_feed_dynamics,
            untrusted_output=True,
            deferred=True,
            remote_guest_allowed=False,
        ),
        replace=True,
    )

    registry.register(
        ToolSpec(
            capabilities=ToolCapabilities(data=("learning.write",), network=True),
            name="bili_notifications",
            display_name="查看B站消息与回评",
            description=(
                "查看 B 站消息中心的未读数（unread）、网友回复详情（replies）、收到的赞（likes），"
                "或礼貌回复某条网友评论（reply_comment）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["unread", "replies", "likes", "reply_comment"],
                        "description": "操作类型：unread=查未读数，replies=看回复详情，likes=看谁赞了我，reply_comment=回复评论",
                    },
                    "oid": {"type": ["integer", "string"], "description": "reply_comment 必填：目标稿件/动态 subject_id"},
                    "subject_type": {"type": "integer", "description": "reply_comment 可选：评论区类型，默认 1"},
                    "root_rpid": {"type": ["integer", "string"], "description": "reply_comment 必填：根评论 ID"},
                    "parent_rpid": {"type": ["integer", "string"], "description": "reply_comment 必填：被回复的评论 ID"},
                    "message": {"type": "string", "description": "reply_comment 必填：自然口语的简短回复（2-240字，直给反应，禁用「」『』与主持人式总结，禁涉政）"},
                },
                "additionalProperties": False,
            },
            handler=tool_bili_notifications,
            untrusted_output=True,
            deferred=True,
            remote_guest_allowed=False,
        ),
        replace=True,
    )

    registry.register(
        ToolSpec(
            capabilities=ToolCapabilities(data=("learning.write",), network=True),
            name="bili_follow_up",
            display_name="B站关注列表与关注UP主",
            description=(
                "查询当前账号已关注的 UP 主列表（list_followings），"
                "或在遇到特别对胃口的创作者时关注（follow）/取消关注（unfollow）对方（支持直接传视频 BV 号自动识别作者）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list_followings", "follow", "unfollow"],
                        "description": "list_followings=查看关注列表，follow=关注 UP 主，unfollow=取消关注",
                    },
                    "mid": {"type": ["integer", "string"], "description": "目标 UP 主的 UID（若传了 url 可省略）"},
                    "url": {"type": "string", "description": "可选：该 UP 主的视频链接或 BV 号，会自动解析作者 UID"},
                    "limit": {"type": "integer", "description": "list_followings 时返回数量，默认 15"},
                },
                "additionalProperties": False,
            },
            handler=tool_bili_follow_up,
            untrusted_output=True,
            deferred=True,
            remote_guest_allowed=False,
        ),
        replace=True,
    )

    if cfg.allow_write_actions:
        registry.register(
            ToolSpec(
                capabilities=ToolCapabilities(data=("learning.write",), network=True),
                name="bili_interact_video",
                display_name="B站视频三连互动",
                description=(
                    "对喜欢的 B 站视频执行点赞（like）、投币（coins: 0/1/2，受每日上限保护）、"
                    "加入默认收藏夹（favorite）或加入稍后再看（toview），并同步记录到「观察日常 → 见闻足迹」。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "url": {"type": "string", "description": "B 站视频链接或 BV 号"},
                        "like": {"type": "boolean", "description": "是否点赞，默认 true"},
                        "coins": {"type": "integer", "enum": [0, 1, 2], "description": "投币数量（0/1/2），仅对真正惊艳的视频投币"},
                        "favorite": {"type": "boolean", "description": "是否加入默认收藏夹，默认 false"},
                        "toview": {"type": "boolean", "description": "是否加入稍后再看，默认 false"},
                    },
                    "required": ["url"],
                    "additionalProperties": False,
                },
                handler=tool_bili_interact_video,
                deferred=True,
                remote_guest_allowed=False,
            ),
            replace=True,
        )

    if cfg.allow_dynamics:
        registry.register(
            ToolSpec(
                capabilities=ToolCapabilities(data=("learning.write",), network=True),
                name="bili_post_dynamic",
                display_name="发布B站个人动态",
                description=(
                    "在 B 站账号主页发布一条个人文字动态（如看片碎碎念、日常心情或附带某个视频 BV 号的安利分享），"
                    "同步展示在「观察日常 → 见闻足迹」，受每日条数上限保护。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "content": {"type": "string", "description": "动态正文（4-500字，像真人随手记一句，直给真实感受不写观后感，禁用「」『』与空洞总结，禁涉政）"},
                        "share_url": {"type": "string", "description": "可选：顺带分享安利的视频链接或 BV 号"},
                    },
                    "required": ["content"],
                    "additionalProperties": False,
                },
                handler=tool_bili_post_dynamic,
                deferred=True,
                remote_guest_allowed=False,
            ),
            replace=True,
        )
