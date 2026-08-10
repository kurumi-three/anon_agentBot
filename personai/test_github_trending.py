"""GitHub 热门速报单测：查询拼装、去重、排版、口播文本、调度动作分派。

不打真网络：httpx.get 全部 patch。
"""
from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from personai import github_trending as gt  # noqa: E402
from personai import scheduled_tasks as st  # noqa: E402


def _repo(name: str, stars: int = 100, lang: str = "Python", desc: str = "说明") -> dict:
    return {
        "full_name": name,
        "html_url": f"https://github.com/{name}",
        "stargazers_count": stars,
        "language": lang,
        "description": desc,
        "created_at": "2026-08-01T00:00:00Z",
    }


class _FakeResponse:
    def __init__(self, payload: dict, status: int = 200) -> None:
        self._payload = payload
        self.status_code = status

    def json(self) -> dict:
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class BuildQueryTest(unittest.TestCase):
    _NOW = datetime(2026, 8, 8)

    def test_days_and_stars(self) -> None:
        q = gt.build_query(days=7, min_stars=50, now=self._NOW)
        self.assertIn("created:>2026-08-01", q)
        self.assertIn("stars:>50", q)

    def test_language_alias(self) -> None:
        self.assertIn("language:Python", gt.build_query(language="py", now=self._NOW))
        self.assertIn("language:Rust", gt.build_query(language="rust", now=self._NOW))
        self.assertIn(
            "language:TypeScript", gt.build_query(language="ts", now=self._NOW)
        )

    def test_no_language_omits_clause(self) -> None:
        self.assertNotIn("language:", gt.build_query(now=self._NOW))

    def test_days_clamped(self) -> None:
        q = gt.build_query(days=999, now=self._NOW)
        self.assertIn("created:>2026-05-10", q)  # 上限 90 天

    def test_unknown_language_passthrough(self) -> None:
        self.assertIn("language:Zig", gt.build_query(language="Zig", now=self._NOW))


class FetchTest(unittest.TestCase):
    def test_parses_items(self) -> None:
        payload = {"items": [_repo("a/one", 1200), _repo("b/two", 300)]}
        with patch("httpx.get", return_value=_FakeResponse(payload)):
            repos = gt.fetch_trending(limit=5)
        self.assertEqual([r["fullName"] for r in repos], ["a/one", "b/two"])
        self.assertEqual(repos[0]["stars"], 1200)

    def test_rate_limit_raises_readable(self) -> None:
        with patch("httpx.get", return_value=_FakeResponse({}, status=403)):
            with self.assertRaises(RuntimeError) as ctx:
                gt.fetch_trending()
        self.assertIn("限流", str(ctx.exception))

    def test_malformed_payload_returns_empty(self) -> None:
        with patch("httpx.get", return_value=_FakeResponse({"items": "不是列表"})):
            self.assertEqual(gt.fetch_trending(), [])

    def test_token_used_when_present(self) -> None:
        captured: dict = {}

        def fake_get(url, **kwargs):
            captured.update(kwargs.get("headers") or {})
            return _FakeResponse({"items": []})

        with patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_test"}), patch(
            "httpx.get", side_effect=fake_get
        ):
            gt.fetch_trending()
        self.assertEqual(captured.get("Authorization"), "Bearer ghp_test")


class DedupeTest(unittest.TestCase):
    def test_filter_new_skips_seen(self) -> None:
        repos = [{"fullName": "a/b"}, {"fullName": "c/d"}]
        self.assertEqual(
            [r["fullName"] for r in gt.filter_new(repos, ["a/b"], limit=5)], ["c/d"]
        )

    def test_filter_new_respects_limit(self) -> None:
        repos = [{"fullName": f"x/{i}"} for i in range(10)]
        self.assertEqual(len(gt.filter_new(repos, [], limit=3)), 3)

    def test_seen_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "seen.json"
            gt.save_seen(["a/b", "c/d"], path)
            self.assertEqual(gt.load_seen(path), ["a/b", "c/d"])

    def test_seen_corrupt_returns_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "seen.json"
            path.write_text("坏的", "utf-8")
            self.assertEqual(gt.load_seen(path), [])

    def test_seen_capped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "seen.json"
            gt.save_seen([f"r/{i}" for i in range(600)], path)
            self.assertEqual(len(gt.load_seen(path)), 400)

    def test_collect_dedupes_across_runs(self) -> None:
        payload = {"items": [_repo("a/one"), _repo("b/two"), _repo("c/three")]}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "seen.json"
            with patch("httpx.get", return_value=_FakeResponse(payload)):
                first, text1 = gt.collect_digest(limit=3, seen_path=path)
                second, text2 = gt.collect_digest(limit=3, seen_path=path)
        self.assertEqual(len(first), 3)
        self.assertEqual(second, [])  # 同一批数据第二次全被滤掉
        self.assertTrue(text1)
        self.assertEqual(text2, "")

    def test_collect_network_failure_is_quiet(self) -> None:
        with patch("httpx.get", side_effect=RuntimeError("断网")):
            repos, text = gt.collect_digest()
        self.assertEqual(repos, [])
        self.assertEqual(text, "")


class FormatTest(unittest.TestCase):
    def test_digest_lists_all(self) -> None:
        repos = [
            {"fullName": "a/one", "stars": 1500, "language": "Rust", "description": "工具"},
            {"fullName": "b/two", "stars": 200, "language": "", "description": ""},
        ]
        text = gt.format_digest(repos, days=7)
        self.assertIn("最近 7 天", text)
        self.assertIn("a/one", text)
        self.assertIn("1.5k 星", text)
        self.assertIn("未标语言", text)
        self.assertIn("没写简介", text)

    def test_digest_empty(self) -> None:
        self.assertEqual(gt.format_digest([]), "")

    def test_spoken_stars_reads_naturally(self) -> None:
        # 不该出现「11 千多」这种别扭说法
        self.assertEqual(gt.spoken_stars(11596), "1 万多")
        self.assertEqual(gt.spoken_stars(1500), "1.5 千")
        self.assertEqual(gt.spoken_stars(2000), "2 千多")
        self.assertEqual(gt.spoken_stars(300), "300")

    def test_speech_omits_owner_and_url(self) -> None:
        repos = [
            {"fullName": "firecrawl/anydoc", "stars": 11596, "description": "转文档"},
            {"fullName": "b/two", "stars": 100, "description": ""},
        ]
        speech = gt.format_speech(repos)
        self.assertIn("anydoc", speech)
        self.assertNotIn("firecrawl/", speech)
        self.assertNotIn("http", speech)
        self.assertIn("1 万多", speech)
        self.assertIn("2 个新项目", speech)

    def test_speech_empty(self) -> None:
        self.assertEqual(gt.format_speech([]), "")


class ScheduleActionTest(unittest.TestCase):
    def test_normalize_github_action(self) -> None:
        job = st.normalize_job(
            {
                "name": "GitHub 速报",
                "schedule": {"kind": "daily", "at": "10:00"},
                "action": {
                    "kind": "github_trending",
                    "days": 999,
                    "minStars": 100,
                    "count": 99,
                    "language": "py",
                    "speak": True,
                },
            }
        )
        assert job is not None
        action = job["action"]
        self.assertEqual(action["kind"], "github_trending")
        self.assertEqual(action["days"], 90)  # 收敛到上限
        self.assertEqual(action["count"], 10)
        self.assertEqual(action["minStars"], 100)
        self.assertTrue(action["speak"])

    def test_defaults(self) -> None:
        job = st.normalize_job({"action": {"kind": "github_trending"}})
        assert job is not None
        self.assertEqual(job["action"]["days"], 7)
        self.assertEqual(job["action"]["count"], 5)
        self.assertFalse(job["action"]["speak"])

    def test_dispatch_notifies(self) -> None:
        from personai.services.scheduler_service import SchedulerService

        service = SchedulerService()
        repos = [{"fullName": "a/one", "stars": 1000, "description": "x"}]
        with patch(
            "personai.github_trending.collect_digest", return_value=(repos, "速报正文")
        ), patch(
            "personai.services.notification_service.notify", return_value=True
        ) as mock_notify:
            service.run_job(
                {"id": "j1", "name": "GitHub", "action": {"kind": "github_trending"}}
            )
            # 动作在后台线程，等它跑完
            for _ in range(50):
                with service._lock:
                    if "j1" not in service._running:
                        break
                import time

                time.sleep(0.02)
        mock_notify.assert_called_once()
        self.assertIn("速报正文", mock_notify.call_args[0][1])

    def test_dispatch_quiet_when_nothing_new(self) -> None:
        from personai.services.scheduler_service import SchedulerService

        service = SchedulerService()
        with patch(
            "personai.github_trending.collect_digest", return_value=([], "")
        ), patch(
            "personai.services.notification_service.notify", return_value=True
        ) as mock_notify:
            service.run_job(
                {"id": "j2", "name": "GitHub", "action": {"kind": "github_trending"}}
            )
            for _ in range(50):
                with service._lock:
                    if "j2" not in service._running:
                        break
                import time

                time.sleep(0.02)
        mock_notify.assert_not_called()


if __name__ == "__main__":
    unittest.main()
