"""站点取数规则库 + JS 空壳页自救。

要解决的事：越来越多页面是 JS 空壳——服务端发回来的 HTML 里没有正文。
实例：`db.18183.com/sjzmm/` 的每日密码，抽出来的正文只有
「正在读取日期… / 待刷新 / 最后更新 --」共 161 字，一个密码都没有。
桌宠没有浏览器，抓到的就是这堆占位符，于是要么答不出、要么瞎猜一个数字。

做法（三步全自动，模型不用学任何新工具）：

1. 抓之前先查规则库：命中就直接打真地址。一次 HTTP，比渲染又快又准。
2. 抓到的正文像空壳 → 扒页面内联 JS 里的接口线索，拼候选 URL 逐个试打。
3. 试通了就把规则存进规则库；同时把 URL 里的日期泛化成 {today} 之类的占位符，
   否则规则明天就过期。下次同域名直接走第 1 步。

参考 fivefilters/ftr-site-config 的「每站配置」思路，但不引入它的格式：
本项目一律用 .personai 下的 JSON，本地优先、可在设置页查看和删除。

安全（规则是「可执行意图」，比普通记忆危险得多）：
- 落盘前必须真的打通并拿到实质数据；模型说「我觉得接口是这个」不算。
- 规则里的 URL 每次使用都重新过 check_url（SSRF / 黑白名单），不缓存判定结果。
- **只接受与原始页面同源的候选地址**：页面正文是不可信输入，若允许跨域，
  页面里一句注入就能把规则指向攻击者的服务器，而且会被持久化下来。
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional
from urllib.parse import urljoin, urlparse

from ..config import atomic_write_json, get_personai_dir, load_json_guarded
from personai.common.log import get_logger

_log = get_logger("tools.site_rules")

_lock = threading.Lock()

# 规则条数上限，超了淘汰「最久没用过」的。规则很小，但无上限的自增文件迟早出事。
MAX_RULES = 40

# 空壳判定：正文短于此且命中占位符特征词才算空壳。
# 双条件是刻意的——只看长度会误伤真的很短的页面，只看特征词会误伤讲「加载中」的文章。
SHELL_MAX_CHARS = 400

_SHELL_MARKERS = (
    "正在读取",
    "正在加载",
    "加载中",
    "请稍候",
    "待刷新",
    "待配置",
    "暂无数据",
    "数据加载",
    "loading",
    "please wait",
)

# 静态资源后缀：出现在 JS 字符串里也不可能是数据接口，直接排除以省请求。
_ASSET_SUFFIXES = (
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico",
    ".css", ".woff", ".woff2", ".ttf", ".mp4", ".mp3", ".zip",
)

# 中国站点按北京时间跨日。写死 UTC+8 而不是取本机时区：
# 判定要确定、可测，且这类「每日更新」页面本来就按发布方的时区滚动。
_CN_TZ = timezone(timedelta(hours=8))


def _rules_path():
    return get_personai_dir() / "site-rules.json"


def _now(now: Optional[datetime] = None) -> datetime:
    return now if now is not None else datetime.now(_CN_TZ)


# ── 存储 ──


def load_rules() -> list[dict[str, Any]]:
    """读规则库。文件缺失/损坏都返回空列表（load_json_guarded 负责隔离现场）。"""
    raw = load_json_guarded(_rules_path(), {})
    rules = raw.get("rules") if isinstance(raw, dict) else None
    if not isinstance(rules, list):
        return []
    return [r for r in rules if isinstance(r, dict) and r.get("match")]


def _save_rules(rules: list[dict[str, Any]]) -> None:
    atomic_write_json(_rules_path(), {"version": 1, "rules": rules})


def forget_rule(match: str) -> bool:
    """删一条规则（设置页用）。返回是否真的删掉了。"""
    key = str(match or "").strip()
    if not key:
        return False
    with _lock:
        rules = load_rules()
        kept = [r for r in rules if str(r.get("match")) != key]
        if len(kept) == len(rules):
            return False
        _save_rules(kept)
    return True


def clear_rules() -> int:
    """清空整个规则库,返回清掉的条数。

    不是破坏性操作:规则是自动学来的,下次抓同一个空壳页会重新探源学回来。
    """
    with _lock:
        count = len(load_rules())
        if count:
            _save_rules([])
    return count


def describe_rules() -> list[str]:
    """给诊断页看的一行式摘要,最近用过的排前面。

    时间戳只精确到秒,同秒学到的多条会并列;用命中次数做次级键打破并列,
    否则「最近用过的排前面」在同一秒内就退化成了插入顺序。
    """

    def _sort_key(rule: dict[str, Any]) -> tuple[str, int]:
        recency = str(rule.get("lastUsedAt") or rule.get("learnedAt") or "")
        return recency, _hits(rule)

    lines: list[str] = []
    for rule in sorted(load_rules(), key=_sort_key, reverse=True):
        lines.append(
            f"{rule.get('match')} → {rule.get('urlTemplate')}"
            f"（用过 {_hits(rule)} 次）"
        )
    return lines


def _hits(rule: dict[str, Any]) -> int:
    try:
        return int(rule.get("hits") or 0)
    except (TypeError, ValueError):
        return 0


# ── 空壳判定 ──


def looks_like_shell(text: str) -> bool:
    """抽出来的正文是否只是个 JS 占位骨架。"""
    body = " ".join(str(text or "").split())
    if not body:
        return True
    if len(body) > SHELL_MAX_CHARS:
        return False  # 已经有实质内容，不再折腾
    low = body.lower()
    return any(marker in low for marker in _SHELL_MARKERS)


# ── 日期占位符 ──


def expand_template(template: str, *, now: Optional[datetime] = None, day_offset: int = 0) -> str:
    """把 {today} / {today_compact} / {yesterday} 等占位符换成实际日期。"""
    day = (_now(now) + timedelta(days=day_offset)).date()
    yesterday = day - timedelta(days=1)
    return (
        str(template or "")
        .replace("{today_compact}", day.strftime("%Y%m%d"))
        .replace("{today}", day.isoformat())
        .replace("{yesterday_compact}", yesterday.strftime("%Y%m%d"))
        .replace("{yesterday}", yesterday.isoformat())
    )


def generalize_url(url: str, *, now: Optional[datetime] = None) -> str:
    """把 URL 里的「今天/昨天」换回占位符，让规则明天还能用。

    这一步是规则能长期有效的关键：直接存
    `data/daily/2026-08-27.json` 的话，明天就是一条死规则。
    """
    result = str(url or "")
    base = _now(now).date()
    # 先替长的（带横杠的 ISO），再替紧凑格式，避免 20260827 被 ISO 分支切坏
    for offset, iso_key, compact_key in (
        (0, "{today}", "{today_compact}"),
        (-1, "{yesterday}", "{yesterday_compact}"),
    ):
        day = base + timedelta(days=offset)
        result = result.replace(day.isoformat(), iso_key)
        result = result.replace(day.strftime("%Y%m%d"), compact_key)
    return result


# ── 规则匹配 ──


def _match_key(url: str) -> str:
    """URL → 用于比对的 "host/path" 键。"""
    parsed = urlparse(str(url or ""))
    host = (parsed.hostname or "").lower()
    path = parsed.path or "/"
    return f"{host}{path}"


def find_rule(url: str) -> Optional[dict[str, Any]]:
    """找命中的规则；多条命中时取 match 最长的（最具体的赢）。"""
    key = _match_key(url)
    if not key:
        return None
    best: Optional[dict[str, Any]] = None
    for rule in load_rules():
        pattern = str(rule.get("match") or "")
        if not pattern:
            continue
        if key == pattern or key.startswith(pattern):
            if best is None or len(pattern) > len(str(best.get("match") or "")):
                best = rule
    return best


def remember_rule(
    page_url: str,
    data_url: str,
    *,
    note: str = "",
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """记下「这个页面的数据其实在那个地址」。data_url 里的日期会被泛化。"""
    match = _match_key(page_url)
    template = generalize_url(data_url, now=now)
    stamp = _now(now).isoformat(timespec="seconds")
    rule = {
        "match": match,
        "urlTemplate": template,
        "note": str(note or ""),
        "learnedAt": stamp,
        "lastUsedAt": stamp,
        "hits": 0,
    }
    with _lock:
        rules = [r for r in load_rules() if str(r.get("match")) != match]
        rules.append(rule)
        if len(rules) > MAX_RULES:
            # 淘汰最久没用过的；缺 lastUsedAt 的当成最旧
            rules.sort(key=lambda r: str(r.get("lastUsedAt") or ""))
            rules = rules[len(rules) - MAX_RULES :]
        _save_rules(rules)
    _log.info("学到取数规则：%s → %s", match, template)
    return rule


def touch_rule(match: str, *, now: Optional[datetime] = None) -> None:
    """规则命中一次，记账（用于淘汰排序，也让设置页能看出哪条在用）。"""
    key = str(match or "")
    with _lock:
        rules = load_rules()
        changed = False
        for rule in rules:
            if str(rule.get("match")) == key:
                rule["lastUsedAt"] = _now(now).isoformat(timespec="seconds")
                try:
                    rule["hits"] = int(rule.get("hits") or 0) + 1
                except (TypeError, ValueError):
                    rule["hits"] = 1
                changed = True
                break
        if changed:
            _save_rules(rules)


# ── 从页面 JS 里扒接口 ──


def _same_origin(candidate: str, base: str) -> bool:
    """候选地址必须与原页面同主机。

    这是防提示注入的核心一条：页面内容不可信，若允许它把规则指向别的域名，
    一次注入就能变成持久化的「桌宠自愿去访问攻击者服务器」。
    """
    a, b = urlparse(candidate), urlparse(base)
    host_a = (a.hostname or "").lower()
    host_b = (b.hostname or "").lower()
    return bool(host_a) and host_a == host_b


def _inline_scripts(html: str) -> str:
    return " ".join(
        re.findall(r"<script[^>]*>(.*?)</script>", str(html or ""), re.S | re.I)
    )


def _path_like_strings(js: str) -> list[str]:
    """内联 JS 里所有「看起来像路径 / URL」的字符串字面量。"""
    found: list[str] = []
    seen: set[str] = set()
    for raw in re.findall(r"""['"`]([^'"`\s{}<>()]{3,120})['"`]""", js):
        value = raw.strip()
        if not value or value in seen:
            continue
        low = value.lower()
        if low.endswith(_ASSET_SUFFIXES):
            continue
        # 要么是绝对 http URL，要么像个相对路径（含 / 或以数据类后缀结尾）
        if not (
            low.startswith("http://")
            or low.startswith("https://")
            or "/" in value
            or low.endswith(".json")
        ):
            continue
        if low.startswith("http") and "://" not in low:
            continue
        seen.add(value)
        found.append(value)
    return found


def _score(path: str) -> int:
    """候选优先级：越像「日期化的 JSON 数据接口」越先试，省请求也更准。"""
    low = path.lower()
    score = 0
    if low.endswith(".json"):
        score += 40
    if "api" in low:
        score += 20
    if "data" in low:
        score += 15
    if low.endswith(".js"):
        score -= 10  # 是数据但裹着代码，排在 JSON 之后
    return score


def discover_candidates(
    html: str,
    base_url: str,
    *,
    now: Optional[datetime] = None,
    limit: int = 10,
) -> list[str]:
    """从空壳页的内联 JS 里推出候选数据地址（已按优先级排序、同源过滤、限量）。

    覆盖最常见的两种写法：
      const API = "data/daily";  ... fetch(`${API}/${today}.json`)
      fetch("/api/daily?date=...")
    第一种拼接发生在运行时，静态扫描看不到完整 URL，所以这里对每个路径常量
    补上「/{日期}.json」等常见变体去试——试通了才算，试不通就丢掉。
    """
    js = _inline_scripts(html)
    paths = _path_like_strings(js)
    if not paths:
        return []

    day = _now(now).date()
    variants: list[str] = []
    for path in sorted(paths, key=_score, reverse=True):
        low = path.lower()
        if low.endswith(".json"):
            variants.append(path)
            continue
        if low.endswith(".js"):
            variants.append(path)
            continue
        # 目录型常量：补日期文件名的常见形态
        variants.append(f"{path.rstrip('/')}/{day.isoformat()}.json")
        variants.append(f"{path.rstrip('/')}/{day.strftime('%Y%m%d')}.json")
        variants.append(f"{path.rstrip('/')}.json")
        variants.append(path)

    out: list[str] = []
    seen: set[str] = set()
    for variant in variants:
        absolute = variant if variant.lower().startswith("http") else urljoin(base_url, variant)
        if absolute in seen:
            continue
        seen.add(absolute)
        if not _same_origin(absolute, base_url):
            continue
        out.append(absolute)
        if len(out) >= max(1, int(limit)):
            break
    return out


# ── 试打候选、判定是否拿到真数据 ──


def looks_like_data(text: str, content_type: str = "") -> bool:
    """这次响应是否算「拿到了实质数据」。

    JSON 能解析且非空 → 算。否则要求是够长且不像空壳的文本。
    宁可判严：判松了会把一个无关的 JS 文件当成答案存成规则。
    """
    body = str(text or "").strip()
    if not body:
        return False
    if "json" in (content_type or "").lower() or body[:1] in "{[":
        try:
            parsed = json.loads(body)
        except (ValueError, TypeError):
            return False
        if isinstance(parsed, dict):
            return len(parsed) > 0
        if isinstance(parsed, list):
            return len(parsed) > 0
        return False
    return len(body) > SHELL_MAX_CHARS and not looks_like_shell(body)


def try_candidates(
    candidates: list[str],
    fetch_fn: Callable[[str], tuple[str, str, str, bool]],
) -> Optional[tuple[str, str, str]]:
    """按顺序试打候选地址，返回第一个拿到实质数据的 (最终URL, content_type, 正文)。

    fetch_fn 由调用方注入（web.py 传自己那个逐跳校验 SSRF 的抓取函数），
    所以本模块不自己发请求，也就不可能绕过既有的安全校验。
    """
    for url in candidates:
        try:
            final_url, content_type, body, _truncated = fetch_fn(url)
        except Exception as exc:  # noqa: BLE001 — 试探失败是常态，静默换下一个
            _log.debug("候选地址不通 %s: %s", url, type(exc).__name__)
            continue
        if looks_like_data(body, content_type):
            return final_url, content_type, body
    return None
