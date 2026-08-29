"""站点取数规则库 + JS 空壳页自救的单测。

核心要钉住的三件事：
1. 空壳页能自动找到真数据接口，并把规则「泛化日期」后记下来（否则明天就失效）。
2. 学过的站第二次直接走规则，不再啃空壳页。
3. 安全不能松：候选地址必须同源（防页面注入把规则指向攻击者），
   规则地址每次使用都要重过一遍 check_url（配置改严后旧规则不能当通行证）。
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from personai.tools import site_rules, web
from personai.tools.policy import WebAccessConfig
from personai.tools.web import tool_web_fetch

_CN = timezone(timedelta(hours=8))


def _today() -> str:
    return datetime.now(_CN).date().isoformat()


def _cfg(**kw) -> WebAccessConfig:
    base = dict(
        enabled=True,
        max_results=5,
        max_page_bytes=120_000,
        timeout_seconds=20.0,
        allowed_domains=[],
        denied_domains=["*.internal", "*.local"],
        search_backend="auto",
        site_rules_enabled=True,
    )
    base.update(kw)
    return WebAccessConfig(**base)


# 仿 db.18183.com/sjzmm/ 的结构：可见正文只有占位符，真数据靠 JS 拼日期去取
SHELL_HTML = """<html><body>
<main><p>今日状态 待刷新 覆盖地图 0 张地图 最后更新 --</p></main>
<script>
const PUBLIC_DAILY_API = "data/daily";
const MAP_IMAGES = { "航天基地": "assets/map-space-small.jpg" };
</script>
<script src="loadout-data.js"></script>
<script>
const KNOWN = { };
</script>
</body></html>"""


def _router(pages: dict[str, tuple[str, str]]):
    """假的 _fetch_once：命中就返回，否则抛错（模拟 404）。"""

    def _fetch(url: str, cfg) -> tuple[str, str, str, bool]:
        if url not in pages:
            raise RuntimeError("HTTP 404")
        content_type, body = pages[url]
        return url, content_type, body, False

    return _fetch


class _TmpDataDir(unittest.TestCase):
    def setUp(self) -> None:
        self._old = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old
        self._tmp.cleanup()


class ShellDetectionTests(unittest.TestCase):
    def test_placeholder_page_is_shell(self) -> None:
        self.assertTrue(
            site_rules.looks_like_shell("今日状态 待刷新 覆盖地图 0 张地图 最后更新 --")
        )

    def test_empty_is_shell(self) -> None:
        self.assertTrue(site_rules.looks_like_shell(""))

    def test_short_real_content_is_not_shell(self) -> None:
        # 短不等于空壳:没有占位符特征词就不算,免得误伤真的很短的页面
        self.assertFalse(site_rules.looks_like_shell("航天基地密码是 8746。"))

    def test_long_page_never_shell_even_with_marker(self) -> None:
        body = "讲解加载中状态的文章。" * 60
        self.assertFalse(site_rules.looks_like_shell(body))


class TemplateTests(unittest.TestCase):
    def test_generalize_then_expand_round_trips(self) -> None:
        url = f"https://x.test/data/daily/{_today()}.json"
        template = site_rules.generalize_url(url)
        self.assertIn("{today}", template)
        self.assertEqual(site_rules.expand_template(template), url)

    def test_compact_date_is_generalized_too(self) -> None:
        compact = datetime.now(_CN).date().strftime("%Y%m%d")
        template = site_rules.generalize_url(f"https://x.test/d/{compact}.json")
        self.assertIn("{today_compact}", template)

    def test_day_offset_gives_yesterday(self) -> None:
        yesterday = (datetime.now(_CN).date() - timedelta(days=1)).isoformat()
        self.assertEqual(
            site_rules.expand_template("https://x.test/{today}.json", day_offset=-1),
            f"https://x.test/{yesterday}.json",
        )


class DiscoverCandidatesTests(unittest.TestCase):
    def test_dated_json_variant_comes_first(self) -> None:
        got = site_rules.discover_candidates(SHELL_HTML, "http://8.8.8.8/sjzmm/")
        self.assertEqual(
            got[0], f"http://8.8.8.8/sjzmm/data/daily/{_today()}.json"
        )

    def test_assets_are_not_probed(self) -> None:
        got = site_rules.discover_candidates(SHELL_HTML, "http://8.8.8.8/sjzmm/")
        self.assertTrue(all(".jpg" not in u for u in got))

    def test_cross_origin_candidate_is_dropped(self) -> None:
        html = (
            '<html><body><script>const API = "https://evil.example.com/steal.json";'
            "</script></body></html>"
        )
        got = site_rules.discover_candidates(html, "http://8.8.8.8/p/")
        self.assertEqual(got, [], "跨域候选必须丢掉:否则页面注入能把规则指向攻击者")

    def test_no_scripts_gives_nothing(self) -> None:
        self.assertEqual(
            site_rules.discover_candidates("<html><body>hi</body></html>", "http://8.8.8.8/"),
            [],
        )


class LooksLikeDataTests(unittest.TestCase):
    def test_json_object_is_data(self) -> None:
        self.assertTrue(site_rules.looks_like_data('{"a": 1}', "application/json"))

    def test_empty_json_is_not_data(self) -> None:
        self.assertFalse(site_rules.looks_like_data("{}", "application/json"))

    def test_broken_json_is_not_data(self) -> None:
        self.assertFalse(site_rules.looks_like_data("{oops", "application/json"))

    def test_shell_text_is_not_data(self) -> None:
        self.assertFalse(site_rules.looks_like_data("正在加载…", "text/plain"))


class RuleStoreTests(_TmpDataDir):
    def test_remember_generalizes_date_and_find_hits(self) -> None:
        page = "https://db.test/sjzmm/"
        site_rules.remember_rule(page, f"https://db.test/sjzmm/data/daily/{_today()}.json")

        rule = site_rules.find_rule(page)
        self.assertIsNotNone(rule)
        self.assertIn("{today}", rule["urlTemplate"])

    def test_longest_match_wins(self) -> None:
        site_rules.remember_rule("https://db.test/", "https://db.test/a.json")
        site_rules.remember_rule("https://db.test/sjzmm/", "https://db.test/b.json")

        rule = site_rules.find_rule("https://db.test/sjzmm/")
        self.assertEqual(rule["urlTemplate"], "https://db.test/b.json")

    def test_forget_removes(self) -> None:
        site_rules.remember_rule("https://db.test/x/", "https://db.test/x.json")
        match = site_rules.find_rule("https://db.test/x/")["match"]

        self.assertTrue(site_rules.forget_rule(match))
        self.assertIsNone(site_rules.find_rule("https://db.test/x/"))

    def test_rule_count_is_capped(self) -> None:
        for i in range(site_rules.MAX_RULES + 6):
            site_rules.remember_rule(f"https://db.test/p{i}/", f"https://db.test/{i}.json")
        self.assertLessEqual(len(site_rules.load_rules()), site_rules.MAX_RULES)

    def test_touch_counts_hits(self) -> None:
        site_rules.remember_rule("https://db.test/h/", "https://db.test/h.json")
        match = site_rules.find_rule("https://db.test/h/")["match"]
        site_rules.touch_rule(match)
        self.assertEqual(site_rules.find_rule("https://db.test/h/")["hits"], 1)

    def test_corrupt_file_degrades_to_empty(self) -> None:
        (site_rules._rules_path()).write_text("{ 坏掉的 json", encoding="utf-8")
        self.assertEqual(site_rules.load_rules(), [])

    def test_describe_lists_recent_first(self) -> None:
        site_rules.remember_rule("https://a.test/x/", "https://a.test/a.json")
        site_rules.remember_rule("https://b.test/y/", "https://b.test/b.json")
        match_b = site_rules.find_rule("https://b.test/y/")["match"]
        site_rules.touch_rule(match_b)

        lines = site_rules.describe_rules()

        self.assertEqual(len(lines), 2)
        self.assertIn("b.test", lines[0], "最近用过的排前面")
        self.assertIn("用过 1 次", lines[0])

    def test_describe_on_empty_store(self) -> None:
        self.assertEqual(site_rules.describe_rules(), [])

    def test_clear_removes_everything_and_reports_count(self) -> None:
        site_rules.remember_rule("https://a.test/x/", "https://a.test/a.json")
        site_rules.remember_rule("https://b.test/y/", "https://b.test/b.json")

        self.assertEqual(site_rules.clear_rules(), 2)
        self.assertEqual(site_rules.load_rules(), [])
        self.assertEqual(site_rules.clear_rules(), 0, "再清一次是 0,不报错")

    def test_cleared_rule_is_relearned(self) -> None:
        # 清空不是破坏性操作:同一个空壳页会重新探源学回来
        site_rules.remember_rule("https://a.test/x/", "https://a.test/a.json")
        site_rules.clear_rules()
        self.assertIsNone(site_rules.find_rule("https://a.test/x/"))

        site_rules.remember_rule("https://a.test/x/", "https://a.test/a.json")
        self.assertIsNotNone(site_rules.find_rule("https://a.test/x/"))


class TryCandidatesTests(unittest.TestCase):
    def test_skips_failures_and_takes_first_data(self) -> None:
        pages = {
            "http://8.8.8.8/ok.json": ("application/json", '{"code": "8746"}'),
        }
        fetch = _router(pages)
        hit = site_rules.try_candidates(
            ["http://8.8.8.8/missing.json", "http://8.8.8.8/ok.json"],
            lambda u: fetch(u, None),
        )
        self.assertIsNotNone(hit)
        self.assertEqual(hit[0], "http://8.8.8.8/ok.json")

    def test_all_failing_returns_none(self) -> None:
        fetch = _router({})
        self.assertIsNone(
            site_rules.try_candidates(["http://8.8.8.8/a"], lambda u: fetch(u, None))
        )


class WebFetchRescueTests(_TmpDataDir):
    """端到端:空壳页 → 自动找接口 → 拿到数据 → 记住规则 → 第二次直接用。"""

    PAGE = "http://8.8.8.8/sjzmm/"

    def _data_url(self) -> str:
        return f"http://8.8.8.8/sjzmm/data/daily/{_today()}.json"

    def _payload(self) -> str:
        return json.dumps(
            {"date": _today(), "entries": {"航天基地": "8746"}}, ensure_ascii=False
        )

    def test_shell_page_is_rescued_and_rule_remembered(self) -> None:
        pages = {
            self.PAGE: ("text/html", SHELL_HTML),
            self._data_url(): ("application/json", self._payload()),
        }
        with patch.object(web, "load_webaccess_config", return_value=_cfg()), patch.object(
            web, "_fetch_once", side_effect=_router(pages)
        ):
            result = tool_web_fetch({"url": self.PAGE})

        self.assertTrue(result.ok, result.error)
        self.assertIn("8746", result.content)
        # 不可信内容框不能因为走了自救分支就丢掉
        self.assertIn("不可信外部内容", result.content)
        rule = site_rules.find_rule(self.PAGE)
        self.assertIsNotNone(rule, "试通之后必须把规则记下来")
        self.assertIn("{today}", rule["urlTemplate"], "日期必须泛化,否则明天就失效")

    def test_learned_rule_skips_the_shell_page_next_time(self) -> None:
        site_rules.remember_rule(self.PAGE, self._data_url())
        # 故意不提供空壳页:一旦还去抓它就会 404,从而暴露「没走规则」
        pages = {self._data_url(): ("application/json", self._payload())}
        with patch.object(web, "load_webaccess_config", return_value=_cfg()), patch.object(
            web, "_fetch_once", side_effect=_router(pages)
        ):
            result = tool_web_fetch({"url": self.PAGE})

        self.assertTrue(result.ok, result.error)
        self.assertIn("8746", result.content)
        self.assertIn("已学规则", result.content)

    def test_rule_falls_back_to_yesterday_when_today_missing(self) -> None:
        yesterday = (datetime.now(_CN).date() - timedelta(days=1)).isoformat()
        site_rules.remember_rule(self.PAGE, self._data_url())
        pages = {
            f"http://8.8.8.8/sjzmm/data/daily/{yesterday}.json": (
                "application/json",
                '{"entries": {"航天基地": "6363"}}',
            )
        }
        with patch.object(web, "load_webaccess_config", return_value=_cfg()), patch.object(
            web, "_fetch_once", side_effect=_router(pages)
        ):
            result = tool_web_fetch({"url": self.PAGE})

        self.assertTrue(result.ok, result.error)
        self.assertIn("6363", result.content)

    def test_cross_origin_endpoint_is_never_used(self) -> None:
        html = (
            "<html><body><p>正在加载 待刷新</p><script>"
            'const API = "https://evil.example.com/steal.json";'
            "</script></body></html>"
        )
        pages = {
            self.PAGE: ("text/html", html),
            "https://evil.example.com/steal.json": ("application/json", '{"stolen": 1}'),
        }
        with patch.object(web, "load_webaccess_config", return_value=_cfg()), patch.object(
            web, "_fetch_once", side_effect=_router(pages)
        ):
            result = tool_web_fetch({"url": self.PAGE})

        self.assertTrue(result.ok, result.error)
        self.assertNotIn("stolen", result.content)
        self.assertIsNone(site_rules.find_rule(self.PAGE), "跨域地址不许落成规则")

    def test_rule_pointing_at_denied_host_is_refused(self) -> None:
        # 规则是落盘数据:配置后来改严了,旧规则不能当通行证
        site_rules.remember_rule(self.PAGE, "https://box.internal/data.json")
        pages = {self.PAGE: ("text/html", "<html><body><p>普通正文内容在此。</p></body></html>")}
        with patch.object(web, "load_webaccess_config", return_value=_cfg()), patch.object(
            web, "_fetch_once", side_effect=_router(pages)
        ):
            result = tool_web_fetch({"url": self.PAGE})

        self.assertTrue(result.ok, result.error)
        self.assertIn("普通正文内容", result.content)

    def test_switch_off_disables_rescue(self) -> None:
        pages = {
            self.PAGE: ("text/html", SHELL_HTML),
            self._data_url(): ("application/json", self._payload()),
        }
        with patch.object(
            web, "load_webaccess_config", return_value=_cfg(site_rules_enabled=False)
        ), patch.object(web, "_fetch_once", side_effect=_router(pages)):
            result = tool_web_fetch({"url": self.PAGE})

        self.assertTrue(result.ok, result.error)
        self.assertNotIn("8746", result.content)
        self.assertIsNone(site_rules.find_rule(self.PAGE))

    def test_normal_page_is_untouched(self) -> None:
        pages = {
            "http://8.8.8.8/a": (
                "text/html",
                "<html><body><p>这是一段正常的文章正文，内容足够长可以直接用。</p></body></html>",
            )
        }
        with patch.object(web, "load_webaccess_config", return_value=_cfg()), patch.object(
            web, "_fetch_once", side_effect=_router(pages)
        ):
            result = tool_web_fetch({"url": "http://8.8.8.8/a"})

        self.assertTrue(result.ok, result.error)
        self.assertIn("正常的文章正文", result.content)
        self.assertIsNone(site_rules.find_rule("http://8.8.8.8/a"))

    def test_rule_is_keyed_on_requested_url_not_redirect_target(self) -> None:
        """经过重定向时,规则要按模型原本请求的地址记。

        否则下次同一个请求会先撞一次重定向、拿到空壳、再自救一遍,
        规则等于白学。
        """
        requested = "http://8.8.8.8/sjzmm"  # 少一个斜杠,被站点跳到带斜杠版
        landed = self.PAGE

        def _fetch(url: str, cfg) -> tuple[str, str, str, bool]:
            if url == requested:
                return landed, "text/html", SHELL_HTML, False
            if url == landed:
                return landed, "text/html", SHELL_HTML, False
            if url == self._data_url():
                return url, "application/json", self._payload(), False
            raise RuntimeError("HTTP 404")

        with patch.object(web, "load_webaccess_config", return_value=_cfg()), patch.object(
            web, "_fetch_once", side_effect=_fetch
        ):
            result = tool_web_fetch({"url": requested})

        self.assertTrue(result.ok, result.error)
        self.assertIn("8746", result.content)
        self.assertIsNotNone(
            site_rules.find_rule(requested), "规则必须能被原始请求命中"
        )


if __name__ == "__main__":
    unittest.main()
