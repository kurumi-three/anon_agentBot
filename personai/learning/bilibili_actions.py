"""Bilibili deep account interactions powering the official `builtin.bilibili` plugin.

Shares the encrypted `SESSDATA` + `bili_jct` credential store and WBI HTTP client
with `bilibili_surf`, enforces daily safety quotas (coins, dynamics, follows,
comment replies), and links actions back into the Companion Life timeline.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import json
from pathlib import Path
import re
import threading
import uuid
from typing import Any

from personai.config import get_personai_dir, load_app_config
from personai.learning import bilibili_surf

MAX_ACTION_LOG = 160
MAX_DAILY_FOLLOWS = 8
REPLY_COOLDOWN_MINUTES = 5
_action_lock = threading.RLock()


@dataclass(frozen=True)
class BilibiliPluginConfig:
    enabled: bool = True
    allow_write_actions: bool = True
    allow_coins: bool = True
    max_daily_coins: int = 2
    allow_dynamics: bool = True
    max_daily_dynamics: int = 2


def load_bilibili_plugin_config() -> BilibiliPluginConfig:
    try:
        root = load_app_config()
    except Exception:  # noqa: BLE001
        root = {}
    plugins_sec = root.get("plugins") if isinstance(root, dict) else None
    sec = plugins_sec.get("bilibili") if isinstance(plugins_sec, dict) else None
    if not isinstance(sec, dict):
        sec = {}

    def _int_clamped(key: str, default: int, low: int, high: int) -> int:
        raw = sec.get(key)
        if raw is None or isinstance(raw, bool):
            return default
        try:
            return max(low, min(int(raw), high))
        except (TypeError, ValueError):
            return default

    return BilibiliPluginConfig(
        enabled=sec.get("enabled") is not False,
        allow_write_actions=sec.get("allowWriteActions") is not False,
        allow_coins=sec.get("allowCoins") is not False,
        max_daily_coins=_int_clamped("maxDailyCoins", 2, 0, 10),
        allow_dynamics=sec.get("allowDynamics") is not False,
        max_daily_dynamics=_int_clamped("maxDailyDynamics", 2, 0, 10),
    )


def _actions_log_path() -> Path:
    d = get_personai_dir() / "memory"
    d.mkdir(parents=True, exist_ok=True)
    return d / "bili-actions.jsonl"


def list_action_records(*, limit: int = 80) -> list[dict[str, Any]]:
    path = _actions_log_path()
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            parsed = json.loads(line)
            if isinstance(parsed, dict) and parsed.get("kind"):
                rows.append(parsed)
    except (OSError, ValueError):
        return []
    rows.reverse()
    return rows[: max(1, min(limit, MAX_ACTION_LOG))]


def _append_action_record(record: dict[str, Any]) -> None:
    with _action_lock:
        path = _actions_log_path()
        existing: list[dict[str, Any]] = []
        if path.is_file():
            try:
                for line in path.read_text(encoding="utf-8").splitlines():
                    if line.strip():
                        parsed = json.loads(line)
                        if isinstance(parsed, dict):
                            existing.append(parsed)
            except (OSError, ValueError):
                pass
        existing.append(record)
        path.write_text(
            "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in existing[-MAX_ACTION_LOG:]),
            encoding="utf-8",
        )


def _require_auth(*, write: bool = True) -> tuple[str, str]:
    sessdata, bili_jct, _ = bilibili_surf._resolve_credentials()
    if not sessdata:
        raise ValueError(
            "尚未配置 B 站 SESSDATA 登录凭证。请在『观察日常』或『设置 → 桌宠 → 人格演化』中填写 Cookie。"
        )
    if write and not bili_jct:
        raise ValueError(
            "该写操作需要同时配置 SESSDATA 与 bili_jct（CSRF 校验码）。请在 B 站冲浪设置中补全 bili_jct。"
        )
    return sessdata, bili_jct


def credential_warnings() -> list[dict[str, str]]:
    sessdata, bili_jct, _ = bilibili_surf._resolve_credentials()
    if not sessdata:
        return [{
            "code": "missing_sessdata",
            "message": "尚未配置 B 站 SESSDATA，深度互动与关注动态需要在『观察日常』中绑定 Cookie 后使用。",
        }]
    if not bili_jct:
        return [{
            "code": "missing_bili_jct",
            "message": "已配置 SESSDATA 但缺少 bili_jct，目前仅能读取关注动态与消息，点赞/投币/发动态需要补全 bili_jct。",
        }]
    return []


def _today_records(kind: str) -> list[dict[str, Any]]:
    today = datetime.now().astimezone().strftime("%Y-%m-%d")
    return [
        item for item in list_action_records(limit=MAX_ACTION_LOG)
        if item.get("kind") == kind and str(item.get("createdAt") or "").startswith(today)
    ]


def _fetch_video_brief(client: Any, bvid: str) -> dict[str, Any]:
    resp = client.get("https://api.bilibili.com/x/web-interface/view", params={"bvid": bvid})
    resp.raise_for_status()
    body = resp.json()
    if body.get("code") != 0 or not isinstance(body.get("data"), dict):
        raise RuntimeError(f"获取视频 {bvid} 信息失败：{body.get('message') or body.get('code')}")
    data = body["data"]
    owner = data.get("owner") or {}
    stat = data.get("stat") or {}
    return {
        "bvid": bvid,
        "aid": int(data.get("aid") or 0),
        "title": str(data.get("title") or bvid),
        "author": str(owner.get("name") or "UP主"),
        "mid": int(owner.get("mid") or 0),
        "cover": str(data.get("pic") or ""),
        "duration": bilibili_surf._format_duration(data.get("duration")),
        "views": int(stat.get("view") or 0),
        "likes": int(stat.get("like") or 0),
    }


def _fetch_my_mid(client: Any) -> int:
    resp = client.get("https://api.bilibili.com/x/web-interface/nav")
    resp.raise_for_status()
    body = resp.json()
    data = body.get("data") or {}
    if body.get("code") != 0 or not data.get("isLogin"):
        raise RuntimeError("B 站登录态已失效（SESSDATA 过期），请更新 Cookie。")
    return int(data.get("mid") or 0)


def interact_video(
    *,
    url_or_bvid: str,
    like: bool = True,
    coins: int = 0,
    favorite: bool = False,
    toview: bool = False,
) -> str:
    """Perform thumbs-up, coin (with daily cap), default-folder favorite, or watch-later on a BV."""
    cfg = load_bilibili_plugin_config()
    if not cfg.allow_write_actions:
        raise ValueError("主人已在『系统 → B站深度互动』中关闭视频互动写权限。")
    bvid = bilibili_surf.extract_bvid(url_or_bvid)
    if not bvid:
        raise ValueError("请提供有效的 B 站 BV 号或视频链接。")
    coin_num = max(0, min(int(coins or 0), 2))
    if not any([like, coin_num > 0, favorite, toview]):
        raise ValueError("请至少指定一项互动操作（like / coins / favorite / toview）。")

    _, bili_jct = _require_auth(write=True)
    applied_tags: list[str] = []
    messages: list[str] = []

    with bilibili_surf._client(timeout=15.0) as client:
        brief = _fetch_video_brief(client, bvid)
        aid = brief["aid"]

        if coin_num > 0:
            if not cfg.allow_coins or cfg.max_daily_coins <= 0:
                messages.append("投币未执行（主人已关闭自动投币或每日上限设为 0）")
            else:
                spent_today = sum(int(r.get("coins") or 0) for r in _today_records("coin"))
                if spent_today + coin_num > cfg.max_daily_coins:
                    messages.append(
                        f"投币跳过（今日已投 {spent_today}/{cfg.max_daily_coins} 枚硬币，已达安全上限）"
                    )
                else:
                    c_resp = client.post(
                        "https://api.bilibili.com/x/web-interface/coin/add",
                        data={
                            "bvid": bvid,
                            "multiply": str(coin_num),
                            "select_like": "1" if like else "0",
                            "csrf": bili_jct,
                        },
                    )
                    c_resp.raise_for_status()
                    c_body = c_resp.json()
                    code = c_body.get("code")
                    if code == 0:
                        applied_tags.append(f"coined:{coin_num}")
                        if like:
                            applied_tags.append("liked")
                        _append_action_record({
                            "id": uuid.uuid4().hex[:10],
                            "kind": "coin",
                            "bvid": bvid,
                            "title": brief["title"],
                            "coins": coin_num,
                            "createdAt": datetime.now().astimezone().isoformat(timespec="seconds"),
                        })
                        messages.append(
                            f"投币 {coin_num} 枚成功" + ("（顺带点赞）" if like else "")
                        )
                    elif code == 34005:
                        applied_tags.append("coined:1")
                        messages.append("该视频之前已投满硬币")
                    else:
                        messages.append(f"投币未成功（{c_body.get('message') or code}）")

        if like and "liked" not in applied_tags:
            l_resp = client.post(
                "https://api.bilibili.com/x/web-interface/archive/like",
                data={"bvid": bvid, "like": "1", "csrf": bili_jct},
            )
            l_resp.raise_for_status()
            l_body = l_resp.json()
            l_code = l_body.get("code")
            if l_code in (0, 65006):
                applied_tags.append("liked")
                messages.append("已点赞" if l_code == 0 else "之前已点过赞")
            else:
                messages.append(f"点赞失败（{l_body.get('message') or l_code}）")

        if favorite and aid:
            my_mid = _fetch_my_mid(client)
            f_list_resp = client.get(
                "https://api.bilibili.com/x/v3/fav/folder/created/list-all",
                params={"up_mid": my_mid, "type": 2, "rid": aid},
            )
            f_list_resp.raise_for_status()
            folders = ((f_list_resp.json().get("data") or {}).get("list")) or []
            if not folders:
                messages.append("未找到可用收藏夹")
            else:
                default_folder = folders[0]
                media_id = default_folder.get("id")
                folder_title = str(default_folder.get("title") or "默认收藏夹")
                fav_resp = client.post(
                    "https://api.bilibili.com/x/v3/fav/resource/deal",
                    data={
                        "rid": str(aid),
                        "type": "2",
                        "add_media_ids": str(media_id),
                        "del_media_ids": "",
                        "platform": "web",
                        "csrf": bili_jct,
                    },
                )
                fav_resp.raise_for_status()
                fav_body = fav_resp.json()
                if fav_body.get("code") == 0:
                    applied_tags.append("favorited")
                    messages.append(f"已加入收藏夹「{folder_title}」")
                else:
                    messages.append(f"收藏失败（{fav_body.get('message') or fav_body.get('code')}）")

        if toview:
            tv_resp = client.post(
                "https://api.bilibili.com/x/v2/history/toview/add",
                data={"bvid": bvid, "csrf": bili_jct},
            )
            tv_resp.raise_for_status()
            tv_body = tv_resp.json()
            if tv_body.get("code") == 0:
                applied_tags.append("toview")
                messages.append("已加入稍后再看")
            else:
                messages.append(f"稍后再看失败（{tv_body.get('message') or tv_body.get('code')}）")

    if applied_tags:
        bilibili_surf.attach_footprint_actions(bvid, applied_tags, fallback_meta=brief)
        bilibili_surf.mark_bvid_seen(bvid)
        bilibili_surf.bump_companion_vitals(mood_delta=3, share_delta=4)

    return f"视频《{brief['title']}》({bvid}) 互动结果：" + "；".join(messages)


def follow_or_list_ups(
    *,
    action: str = "list_followings",
    mid: int | str = 0,
    url_or_bvid: str = "",
    limit: int = 15,
) -> str:
    """List followed UP主s, or follow/unfollow an UP主 by UID or video BV."""
    act = str(action or "list_followings").strip().lower()
    if act == "list_followings":
        _require_auth(write=False)
        cap = max(1, min(int(limit or 15), 30))
        with bilibili_surf._client(timeout=12.0) as client:
            my_mid = _fetch_my_mid(client)
            resp = client.get(
                "https://api.bilibili.com/x/relation/followings",
                params={"vmid": my_mid, "pn": 1, "ps": cap, "order": "desc"},
            )
            resp.raise_for_status()
            body = resp.json()
            if body.get("code") != 0:
                raise RuntimeError(f"读取关注列表失败：{body.get('message') or body.get('code')}")
            data = body.get("data") or {}
            items = data.get("list") or []
            total = int(data.get("total") or len(items))
        if not items:
            return "当前账号还没有关注任何 UP 主。"
        lines = [f"当前共关注 {total} 位 UP 主（展示最近关注的 {len(items)} 位）："]
        for idx, up in enumerate(items, 1):
            uname = str(up.get("uname") or "")
            uid = up.get("mid")
            sign = re.sub(r"\s+", " ", str(up.get("sign") or "")).strip()[:60]
            lines.append(f"{idx}. {uname} (UID: {uid})" + (f" — {sign}" if sign else ""))
        return "\n".join(lines)

    if act not in {"follow", "unfollow"}:
        raise ValueError("action 仅支持 'follow'、'unfollow' 或 'list_followings'。")

    cfg = load_bilibili_plugin_config()
    if not cfg.allow_write_actions:
        raise ValueError("主人已在『系统 → B站深度互动』中关闭账号关注写权限。")
    _, bili_jct = _require_auth(write=True)

    if act == "follow" and len(_today_records("follow")) >= MAX_DAILY_FOLLOWS:
        raise ValueError(f"今日新增关注已达安全上限（{MAX_DAILY_FOLLOWS} 位/天），防止触发风控。")

    target_mid = 0
    try:
        target_mid = int(str(mid or "").strip() or 0)
    except ValueError:
        target_mid = 0
    bvid = bilibili_surf.extract_bvid(url_or_bvid)
    up_name = ""
    brief: dict[str, Any] = {}

    with bilibili_surf._client(timeout=12.0) as client:
        if not target_mid and bvid:
            brief = _fetch_video_brief(client, bvid)
            target_mid = int(brief.get("mid") or 0)
            up_name = str(brief.get("author") or "")
        if target_mid <= 0:
            raise ValueError("请提供目标 UP 主的 mid（UID），或提供该 UP 主的视频 BV 号。")
        resp = client.post(
            "https://api.bilibili.com/x/relation/modify",
            data={
                "fid": str(target_mid),
                "act": "1" if act == "follow" else "2",
                "re_src": "11",
                "csrf": bili_jct,
            },
        )
        resp.raise_for_status()
        body = resp.json()
        code = body.get("code")
        if code not in (0, 22014):  # 22014 = already following
            raise RuntimeError(f"操作失败（code={code}）：{body.get('message')}")

    if act == "follow":
        if bvid:
            bilibili_surf.attach_footprint_actions(bvid, ["followed"], fallback_meta=brief)
        _append_action_record({
            "id": uuid.uuid4().hex[:10],
            "kind": "follow",
            "mid": target_mid,
            "upName": up_name or f"UID:{target_mid}",
            "bvid": bvid,
            "createdAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        })
        bilibili_surf.bump_companion_vitals(mood_delta=3, share_delta=5)
        label = f"「{up_name}」(UID: {target_mid})" if up_name else f"UID {target_mid}"
        return f"已关注 UP 主 {label}。"
    return f"已取消关注 UP 主（UID: {target_mid}）。"


def fetch_following_dynamics(*, type_filter: str = "all", offset: str = "", limit: int = 10) -> str:
    """Read recent Bilibili dynamics posted by followed UP主s."""
    _require_auth(write=False)
    raw_type = str(type_filter or "all").strip().lower()
    api_type = {"all": "all", "video": "video", "article": "article"}.get(raw_type, "all")
    cap = max(1, min(int(limit or 10), 20))
    params: dict[str, Any] = {"timezone_offset": "-480", "type": api_type, "page": 1}
    if offset and str(offset).strip():
        params["offset"] = str(offset).strip()

    with bilibili_surf._client(timeout=15.0) as client:
        resp = client.get("https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/all", params=params)
        resp.raise_for_status()
        body = resp.json()
        if body.get("code") != 0:
            raise RuntimeError(f"读取关注动态流失败（code={body.get('code')}）：{body.get('message')}")
        data = body.get("data") or {}
        items = (data.get("items") or [])[:cap]
        next_offset = str(data.get("offset") or "")

    if not items:
        return "关注的 UP 主暂时没有新动态。"

    lines = [f"关注 UP 主最新动态（共读取 {len(items)} 条，next_offset={next_offset or '无'}）："]
    for idx, item in enumerate(items, 1):
        modules = item.get("modules") or {}
        author_mod = modules.get("module_author") or {}
        dyn_mod = modules.get("module_dynamic") or {}
        stat_mod = modules.get("module_stat") or {}
        author = str(author_mod.get("name") or "UP主")
        pub_time = str(author_mod.get("pub_time") or "")
        desc = re.sub(r"\s+", " ", str(((dyn_mod.get("desc") or {}).get("text")) or "")).strip()
        major = dyn_mod.get("major") or {}
        archive = major.get("archive") or {}
        bvid = str(archive.get("bvid") or "")
        v_title = str(archive.get("title") or "")
        likes = int(((stat_mod.get("like") or {}).get("count")) or 0)
        comments = int(((stat_mod.get("comment") or {}).get("count")) or 0)

        head = f"{idx}. [{author}] {pub_time}".strip()
        if bvid and v_title:
            head += f" 投稿视频《{v_title}》({bvid})"
        lines.append(head)
        if desc:
            lines.append(f"   正文：{desc[:180]}")
        lines.append(f"   互动：{likes} 赞 · {comments} 评论")
    return "\n".join(lines)


def post_personal_dynamic(*, content: str, share_bvid: str = "") -> str:
    """Publish a text status dynamic on Bilibili (optionally referencing a watched BV)."""
    cfg = load_bilibili_plugin_config()
    if not cfg.allow_dynamics or cfg.max_daily_dynamics <= 0:
        raise ValueError("主人已在『系统 → B站深度互动』中关闭发布个人动态权限。")

    clean_text = re.sub(r"\r\n?", "\n", str(content or "")).strip()
    if len(clean_text) < 4:
        raise ValueError("动态内容至少需要 4 个字。")
    if len(clean_text) > 500:
        raise ValueError("单条动态建议控制在 500 字以内。")

    bvid = bilibili_surf.extract_bvid(share_bvid)
    if bvid and bvid not in clean_text:
        clean_text = f"{clean_text}\nhttps://www.bilibili.com/video/{bvid}"

    _, bili_jct = _require_auth(write=True)
    posted_today = _today_records("dynamic")
    if len(posted_today) >= cfg.max_daily_dynamics:
        raise ValueError(
            f"今日发布动态已达上限（{cfg.max_daily_dynamics} 条/天），为保护账号安全今日不再发新动态。"
        )

    payload = {
        "dyn_req": {
            "content": {
                "contents": [
                    {
                        "raw_text": clean_text,
                        "type": 1,
                        "biz_id": "",
                    }
                ]
            },
            "scene": 1,
        }
    }

    with bilibili_surf._client(timeout=15.0) as client:
        resp = client.post(
            "https://api.bilibili.com/x/dynamic/feed/create/dyn",
            params={"csrf": bili_jct, "platform": "web"},
            json=payload,
        )
        resp.raise_for_status()
        body = resp.json()
        if body.get("code") != 0:
            raise RuntimeError(f"B站动态发布被拒（code={body.get('code')}）：{body.get('message')}")
        dyn_id = str(((body.get("data") or {}).get("dyn_id_str")) or "")

    now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
    _append_action_record({
        "id": dyn_id or uuid.uuid4().hex[:10],
        "kind": "dynamic",
        "dynId": dyn_id,
        "content": clean_text,
        "bvid": bvid,
        "createdAt": now_iso,
    })
    if bvid:
        bilibili_surf.attach_footprint_actions(bvid, ["shared_dynamic"])
    bilibili_surf.bump_companion_vitals(mood_delta=6, share_delta=-24)
    return (
        f"已成功发布 B 站个人动态（ID: {dyn_id or '已生成'}，今日第 {len(posted_today) + 1}/{cfg.max_daily_dynamics} 条）：\n"
        f"「{clean_text}」"
    )


def check_or_reply_notifications(
    *,
    action: str = "unread",
    oid: int | str = 0,
    subject_type: int = 1,
    root_rpid: int | str = 0,
    parent_rpid: int | str = 0,
    message: str = "",
) -> str:
    """Check unread Bilibili message counts / recent comment replies, or reply to a comment."""
    act = str(action or "unread").strip().lower()
    if act == "unread":
        _require_auth(write=False)
        with bilibili_surf._client(timeout=12.0) as client:
            resp = client.get("https://api.bilibili.com/x/msgfeed/unread")
            resp.raise_for_status()
            body = resp.json()
            if body.get("code") != 0:
                raise RuntimeError(f"查询未读消息失败：{body.get('message') or body.get('code')}")
            d = body.get("data") or {}
        return (
            f"B 站消息中心未读提醒：回复我的 {int(d.get('reply') or 0)} 条 · "
            f"@我的 {int(d.get('at') or 0)} 条 · 收到的赞 {int(d.get('like') or 0)} 条 · "
            f"系统通知 {int(d.get('sys_msg') or 0)} 条。"
        )

    if act == "replies":
        _require_auth(write=False)
        with bilibili_surf._client(timeout=12.0) as client:
            resp = client.get(
                "https://api.bilibili.com/x/msgfeed/reply",
                params={"platform": "web", "build": 0, "mobi_app": "web"},
            )
            resp.raise_for_status()
            body = resp.json()
            if body.get("code") != 0:
                raise RuntimeError(f"读取回复列表失败：{body.get('message') or body.get('code')}")
            items = ((body.get("data") or {}).get("items")) or []
        if not items:
            return "最近还没有收到评论回复。"
        lines = [f"最近收到的评论回复（前 {min(len(items), 10)} 条，如需回复请传对应 oid / root_rpid / parent_rpid）："]
        for idx, row in enumerate(items[:10], 1):
            user = row.get("user") or {}
            it = row.get("item") or {}
            nick = str(user.get("nickname") or "网友")
            src = re.sub(r"\s+", " ", str(it.get("source_content") or "")).strip()[:120]
            mine = re.sub(r"\s+", " ", str(it.get("target_reply_content") or it.get("title") or "")).strip()[:80]
            subj_id = it.get("subject_id")
            s_type = it.get("type", 1)
            r_id = it.get("root_id") or it.get("source_id")
            p_id = it.get("source_id")
            lines.append(
                f"{idx}. [{nick}] 回复你：「{src}」（原内容：{mine}）\n"
                f"   参数：oid={subj_id}, subject_type={s_type}, root_rpid={r_id}, parent_rpid={p_id}"
            )
        return "\n".join(lines)

    if act == "likes":
        _require_auth(write=False)
        with bilibili_surf._client(timeout=12.0) as client:
            resp = client.get(
                "https://api.bilibili.com/x/msgfeed/like",
                params={"platform": "web", "build": 0, "mobi_app": "web"},
            )
            resp.raise_for_status()
            body = resp.json()
            if body.get("code") != 0:
                raise RuntimeError(f"读取收到的赞失败：{body.get('message') or body.get('code')}")
            total = ((body.get("data") or {}).get("total") or {}).get("items") or []
        if not total:
            return "最近暂无新的获赞记录。"
        lines = [f"最近收到的赞（前 {min(len(total), 8)} 条）："]
        for idx, row in enumerate(total[:8], 1):
            users = [str(u.get("nickname") or "") for u in (row.get("users") or [])[:3] if u.get("nickname")]
            it = row.get("item") or {}
            title = re.sub(r"\s+", " ", str(it.get("title") or "")).strip()[:80]
            who = "、".join(users) + (" 等人" if len(row.get("users") or []) > 3 else "")
            lines.append(f"{idx}. {who or '网友'} 赞了你的内容：「{title}」")
        return "\n".join(lines)

    if act == "reply_comment":
        cfg = load_bilibili_plugin_config()
        if not cfg.allow_dynamics:
            raise ValueError("主人已在『系统 → B站深度互动』中关闭评论回复与动态写权限。")
        clean_msg = re.sub(r"\s+", " ", str(message or "")).strip()
        if len(clean_msg) < 2 or len(clean_msg) > 240:
            raise ValueError("回复内容需在 2～240 字之间。")
        if not oid or not root_rpid or not parent_rpid:
            raise ValueError("回评必须同时传入 oid、root_rpid 和 parent_rpid（可先用 action='replies' 查看）。")

        _, bili_jct = _require_auth(write=True)
        recent_replies = _today_records("reply_comment")
        if len(recent_replies) >= 8:
            raise ValueError("今日回复网友评论已达安全上限（8 条/天）。")
        if recent_replies:
            try:
                last_dt = datetime.fromisoformat(str(recent_replies[0]["createdAt"]))
                if datetime.now().astimezone() - last_dt < timedelta(minutes=REPLY_COOLDOWN_MINUTES):
                    raise ValueError(f"回评间隔至少 {REPLY_COOLDOWN_MINUTES} 分钟，请稍后再回。")
            except ValueError as exc:
                if "间隔" in str(exc):
                    raise

        with bilibili_surf._client(timeout=12.0) as client:
            resp = client.post(
                "https://api.bilibili.com/x/v2/reply/add",
                data={
                    "type": str(int(subject_type or 1)),
                    "oid": str(oid),
                    "root": str(root_rpid),
                    "parent": str(parent_rpid),
                    "message": clean_msg,
                    "plat": "1",
                    "csrf": bili_jct,
                },
            )
            resp.raise_for_status()
            body = resp.json()
            if body.get("code") != 0:
                raise RuntimeError(f"回复发送被拒（code={body.get('code')}）：{body.get('message')}")
            rpid = str(((body.get("data") or {}).get("rpid_str")) or "")

        _append_action_record({
            "id": rpid or uuid.uuid4().hex[:10],
            "kind": "reply_comment",
            "oid": str(oid),
            "message": clean_msg,
            "createdAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        })
        bilibili_surf.bump_companion_vitals(mood_delta=3, share_delta=-8)
        return f"已成功回复网友评论：「{clean_msg}」"

    raise ValueError("action 仅支持 'unread'、'replies'、'likes' 或 'reply_comment'。")
