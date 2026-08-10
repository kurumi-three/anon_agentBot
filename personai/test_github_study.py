"""热门项目精读单测：选题打分、素材取用、要点抽取、笔记落盘、调度动作。

不打真网络、不调真模型：httpx 与 complete_chat 全部 patch。
"""
from __future__ import annotations

import base64
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from personai import github_study as gs  # noqa: E402
from personai import scheduled_tasks as st  # noqa: E402

_NOTE = """## 它解决什么问题
一个文档转换工具。

## 怎么做的
Rust 写的核心库。

## 值得学的地方
- 共享文档模型

## 对 personAi 的启发
1. **直接集成做文档摄入**
   这里是第一条的解释段，不该被当成第二条要点。
   还有续行。
2. **借鉴统一中间表示**：定义 ToolResult
3. `用魔数检测格式`
"""


def _repo(name="a/one", stars=1000, lang="Rust", desc="一个文档转换工具，支持很多格式") -> dict:
    return {
        "fullName": name,
        "url": f"https://github.com/{name}",
        "stars": stars,
        "language": lang,
        "description": desc,
    }


class _FakeResponse:
    def __init__(self, payload, status=200) -> None:
        self._payload = payload
        self.status_code = status

    def json(self):
        return self._payload


class ScoreTest(unittest.TestCase):
    def test_code_project_beats_awesome_list(self) -> None:
        code = _repo("x/tool", 2000, "Rust", "一个能干活的工具，说明比较详细")
        listing = _repo("y/awesome-python", 20000, "", "A curated list of things")
        self.assertGreater(gs.score_candidate(code), gs.score_candidate(listing))

    def test_low_value_markers_penalised(self) -> None:
        for name in (
            "x/awesome-go",
            "x/interview-questions",
            "x/dev-roadmap",
            "x/leetcode-solutions",
        ):
            plain = _repo("x/plain", 500)
            junk = _repo(name, 500, desc="A curated collection")
            self.assertLess(gs.score_candidate(junk), gs.score_candidate(plain), name)

    def test_language_and_description_help(self) -> None:
        with_lang = _repo("a/b", 500, "Python", "说明文字足够长足够具体的一句话描述")
        without = _repo("a/b", 500, "", "")
        self.assertGreater(gs.score_candidate(with_lang), gs.score_candidate(without))

    def test_stars_capped_so_not_dominant(self) -> None:
        # 星数再高也不该压倒「有代码可读」的信号
        huge_list = _repo("x/awesome-all", 999_999, "", "A curated list")
        modest_code = _repo("y/lib", 300, "Go", "一个具体的库，做具体的事情")
        self.assertGreater(gs.score_candidate(modest_code), gs.score_candidate(huge_list))


class PickTargetTest(unittest.TestCase):
    def test_skips_studied(self) -> None:
        repos = [_repo("a/one", 5000), _repo("b/two", 1000)]
        picked = gs.pick_target(repos, ["a/one"])
        assert picked is not None
        self.assertEqual(picked["fullName"], "b/two")

    def test_none_when_all_studied(self) -> None:
        repos = [_repo("a/one")]
        self.assertIsNone(gs.pick_target(repos, ["a/one"]))

    def test_none_on_empty(self) -> None:
        self.assertIsNone(gs.pick_target([], []))

    def test_picks_highest_score(self) -> None:
        repos = [
            _repo("x/awesome-list", 30000, "", "A curated list"),
            _repo("y/real-tool", 800, "Rust", "一个具体的工具，描述写得挺清楚的"),
        ]
        picked = gs.pick_target(repos, [])
        assert picked is not None
        self.assertEqual(picked["fullName"], "y/real-tool")


class FetchTest(unittest.TestCase):
    def test_readme_decoded(self) -> None:
        content = base64.b64encode("# Hello\n正文".encode()).decode()
        payload = {"content": content, "encoding": "base64"}
        with patch("httpx.get", return_value=_FakeResponse(payload)):
            self.assertIn("正文", gs.fetch_readme("a/one"))

    def test_readme_missing_returns_empty(self) -> None:
        with patch("httpx.get", return_value=_FakeResponse({}, status=404)):
            self.assertEqual(gs.fetch_readme("a/one"), "")

    def test_readme_network_error_quiet(self) -> None:
        with patch("httpx.get", side_effect=RuntimeError("断网")):
            self.assertEqual(gs.fetch_readme("a/one"), "")

    def test_languages_and_summary(self) -> None:
        with patch(
            "httpx.get", return_value=_FakeResponse({"Rust": 750, "Python": 250})
        ):
            langs = gs.fetch_languages("a/one")
        self.assertEqual(langs["Rust"], 750)
        summary = gs.format_languages(langs)
        self.assertIn("Rust 75%", summary)
        self.assertIn("Python 25%", summary)

    def test_language_summary_empty(self) -> None:
        self.assertEqual(gs.format_languages({}), "")

    def test_tree_marks_dirs(self) -> None:
        payload = {
            "tree": [
                {"path": "src", "type": "tree"},
                {"path": "README.md", "type": "blob"},
            ]
        }
        with patch("httpx.get", return_value=_FakeResponse(payload)):
            tree = gs.fetch_tree("a/one")
        self.assertEqual(tree, ["src/", "README.md"])

    def test_tree_capped(self) -> None:
        payload = {"tree": [{"path": f"f{i}", "type": "blob"} for i in range(200)]}
        with patch("httpx.get", return_value=_FakeResponse(payload)):
            self.assertLessEqual(len(gs.fetch_tree("a/one")), 60)


class TakeawayTest(unittest.TestCase):
    def test_extracts_only_list_heads(self) -> None:
        items = gs.extract_takeaways(_NOTE)
        self.assertEqual(len(items), 3)
        self.assertIn("直接集成做文档摄入", items[0])
        # 第一条的解释续行不该变成要点
        self.assertFalse(any("解释段" in item for item in items))

    def test_strips_markdown_emphasis(self) -> None:
        items = gs.extract_takeaways(_NOTE)
        for item in items:
            self.assertNotIn("**", item)
            self.assertNotIn("`", item)

    def test_only_from_insight_section(self) -> None:
        items = gs.extract_takeaways(_NOTE)
        self.assertFalse(any("共享文档模型" in item for item in items))

    def test_limit(self) -> None:
        self.assertEqual(len(gs.extract_takeaways(_NOTE, limit=1)), 1)

    def test_empty_note(self) -> None:
        self.assertEqual(gs.extract_takeaways(""), [])

    def test_note_without_section(self) -> None:
        self.assertEqual(gs.extract_takeaways("## 别的\n- 内容够长的一条"), [])


class FormatTest(unittest.TestCase):
    def test_notice_has_repo_and_takeaways(self) -> None:
        text = gs.format_study_notice(_repo(stars=11816), _NOTE)
        self.assertIn("a/one", text)
        self.assertIn("11.8k 星", text)
        self.assertIn("可以借鉴", text)
        self.assertNotIn("**", text)

    def test_speech_no_markdown_no_owner(self) -> None:
        speech = gs.format_study_speech(_repo("firecrawl/anydoc", 11816), _NOTE)
        self.assertIn("anydoc", speech)
        self.assertNotIn("firecrawl/", speech)
        self.assertNotIn("**", speech)
        self.assertIn("1 万多", speech)

    def test_speech_without_takeaways(self) -> None:
        speech = gs.format_study_speech(_repo(), "## 它解决什么问题\n没有启发那节")
        self.assertIn("知识库", speech)


class StudyRepoTest(unittest.TestCase):
    def _material(self, readme="# 项目\n说明"):
        return {
            "repo": _repo(),
            "readme": readme,
            "languages": {"Rust": 100},
            "languageSummary": "Rust 100%",
            "tree": ["src/"],
        }

    def test_returns_note(self) -> None:
        with patch.object(gs, "build_material", return_value=self._material()), patch(
            "personai.provider_client.complete_chat", return_value=_NOTE
        ):
            note, error = gs.study_repo(_repo())
        self.assertEqual(error, "")
        self.assertIn("对 personAi 的启发", note)

    def test_no_material_skips(self) -> None:
        empty = self._material(readme="")
        empty["tree"] = []
        with patch.object(gs, "build_material", return_value=empty):
            note, error = gs.study_repo(_repo())
        self.assertEqual(note, "")
        self.assertIn("跳过", error)

    def test_model_failure_reported(self) -> None:
        with patch.object(gs, "build_material", return_value=self._material()), patch(
            "personai.provider_client.complete_chat", side_effect=RuntimeError("挂了")
        ):
            note, error = gs.study_repo(_repo())
        self.assertEqual(note, "")
        self.assertIn("失败", error)

    def test_empty_reply_reported(self) -> None:
        with patch.object(gs, "build_material", return_value=self._material()), patch(
            "personai.provider_client.complete_chat", return_value="  "
        ):
            _note, error = gs.study_repo(_repo())
        self.assertIn("空", error)

    def test_missing_name(self) -> None:
        _note, error = gs.study_repo({})
        self.assertIn("为空", error)


class SaveNoteTest(unittest.TestCase):
    def test_writes_with_header(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch(
                "personai.tools.learn_skill._learned_root", return_value=Path(tmp)
            ):
                path = gs.save_note(_repo("a/one", 1500), _NOTE)
            assert path is not None
            text = path.read_text("utf-8")
        self.assertIn("a/one", text)
        self.assertIn("1500 星", text)
        self.assertIn("对 personAi 的启发", text)


class StudiedStoreTest(unittest.TestCase):
    def test_round_trip_and_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "seen.json"
            gs.save_studied(["a/b"], path)
            self.assertEqual(gs.load_studied(path), ["a/b"])
            gs.save_studied([f"r/{i}" for i in range(300)], path)
            self.assertEqual(len(gs.load_studied(path)), 200)

    def test_corrupt_returns_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "seen.json"
            path.write_text("坏", "utf-8")
            self.assertEqual(gs.load_studied(path), [])


class RunDailyTest(unittest.TestCase):
    def test_full_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            seen = Path(tmp) / "seen.json"
            with patch(
                "personai.github_trending.fetch_trending", return_value=[_repo()]
            ), patch.object(gs, "study_repo", return_value=(_NOTE, "")), patch.object(
                gs, "save_note", return_value=Path(tmp) / "note.md"
            ):
                result = gs.run_daily_study(seen_path=seen)
            self.assertEqual(result["error"], "")
            self.assertEqual(result["repo"]["fullName"], "a/one")
            self.assertEqual(gs.load_studied(seen), ["a/one"])

    def test_all_studied_reports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            seen = Path(tmp) / "seen.json"
            gs.save_studied(["a/one"], seen)
            with patch(
                "personai.github_trending.fetch_trending", return_value=[_repo()]
            ):
                result = gs.run_daily_study(seen_path=seen)
        self.assertIn("精读过了", result["error"])

    def test_fetch_failure_reported(self) -> None:
        with patch(
            "personai.github_trending.fetch_trending", side_effect=RuntimeError("限流")
        ):
            result = gs.run_daily_study()
        self.assertIn("失败", result["error"])

    def test_no_candidates(self) -> None:
        with patch("personai.github_trending.fetch_trending", return_value=[]):
            self.assertIn("没查到", gs.run_daily_study()["error"])


class ScheduleActionTest(unittest.TestCase):
    def test_normalize_github_study(self) -> None:
        job = st.normalize_job(
            {
                "schedule": {"kind": "daily", "at": "10:00"},
                "action": {"kind": "github_study", "days": 3, "speak": True},
            }
        )
        assert job is not None
        self.assertEqual(job["action"]["kind"], "github_study")
        self.assertEqual(job["action"]["days"], 3)
        self.assertTrue(job["action"]["speak"])

    def test_dispatch_notifies(self) -> None:
        from personai.services.scheduler_service import SchedulerService

        service = SchedulerService()
        result = {"repo": _repo(), "note": _NOTE, "path": Path("x.md"), "error": ""}
        with patch(
            "personai.github_study.run_daily_study", return_value=result
        ), patch(
            "personai.services.notification_service.notify", return_value=True
        ) as mock_notify:
            service.run_job(
                {"id": "s1", "name": "精读", "action": {"kind": "github_study"}}
            )
            self._wait(service, "s1")
        mock_notify.assert_called_once()
        self.assertIn("a/one", mock_notify.call_args[0][0])

    def test_dispatch_quiet_on_error(self) -> None:
        from personai.services.scheduler_service import SchedulerService

        service = SchedulerService()
        with patch(
            "personai.github_study.run_daily_study",
            return_value={"error": "候选项目都精读过了"},
        ), patch(
            "personai.services.notification_service.notify", return_value=True
        ) as mock_notify:
            service.run_job(
                {"id": "s2", "name": "精读", "action": {"kind": "github_study"}}
            )
            self._wait(service, "s2")
        mock_notify.assert_not_called()

    @staticmethod
    def _wait(service, job_id: str) -> None:
        import time

        for _ in range(100):
            with service._lock:
                if job_id not in service._running:
                    return
            time.sleep(0.02)


if __name__ == "__main__":
    unittest.main()
