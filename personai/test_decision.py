"""决策层(decision.py)的降级行为单测：不碰真实模型、不碰真实 app-config。

决策层是加速器不是单点故障，所以重点验证三件事：
  1. 开关关着 → decide() 返回 None，且绝不尝试 import/加载模型；
  2. laya 缺失或加载抛异常 → 返回 None，不抛；
  3. 装了且开着 → 透传 answers，并写一行 JSONL 日志。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from personai import decision


class _FakeAgent:
    device = "cpu"

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def predict(self, state, questions):
        self.calls.append((state, questions))
        return {"answers": self.answers}


def _fake_laya(agent=None, error=None):
    mod = types.ModuleType("laya")

    def load(repo, device=None, subfolder=None):
        if error is not None:
            raise error
        return agent

    mod.load = load
    return mod


class DecisionDegradeTest(unittest.TestCase):
    def setUp(self) -> None:
        decision.reset_for_tests()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._dir = Path(self._tmp.name)
        patcher = mock.patch.object(decision, "get_personai_dir", return_value=self._dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        # 其它测试模块会把 PERSONAI_DECISION_ENABLED 置 0,这里只看 app-config
        env = mock.patch.dict(os.environ, {"PERSONAI_DECISION_ENABLED": ""})
        env.start()
        self.addCleanup(env.stop)
        self._torch = mock.Mock()
        self._torch.get_num_threads.return_value = 32
        self._torch.get_num_interop_threads.return_value = 32
        torch_patch = mock.patch.dict(sys.modules, {'torch': self._torch})
        torch_patch.start()
        self.addCleanup(torch_patch.stop)

    def _config(self, **cfg):
        patcher = mock.patch.object(decision, "load_app_config", return_value={"decision": cfg})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_disabled_returns_none_without_loading(self) -> None:
        self._config(enabled=False)
        with mock.patch.dict(sys.modules, {"laya": None}):
            self.assertIsNone(decision.decide("嗯", {"q": {"type": "noul", "instructions": "x"}}))
        self.assertFalse(decision.get_engine().loaded)

    def test_missing_laya_returns_none(self) -> None:
        self._config(enabled=True)
        with mock.patch.dict(sys.modules, {"laya": None}):
            self.assertIsNone(decision.decide("嗯", {"q": {"type": "noul", "instructions": "x"}}))
        self.assertIn("未安装", decision.get_engine().load_error or "")

    def test_load_failure_returns_none(self) -> None:
        self._config(enabled=True)
        with mock.patch.dict(sys.modules, {"laya": _fake_laya(error=RuntimeError("boom"))}):
            self.assertIsNone(decision.decide("嗯", {"q": {"type": "noul", "instructions": "x"}}))
        self.assertIn("加载失败", decision.get_engine().load_error or "")

    def test_predict_error_returns_none(self) -> None:
        self._config(enabled=True)
        agent = _FakeAgent({})
        agent.predict = lambda *a, **k: (_ for _ in ()).throw(ValueError("bad"))
        with mock.patch.dict(sys.modules, {"laya": _fake_laya(agent)}):
            self.assertIsNone(decision.decide("嗯", {"q": {"type": "noul", "instructions": "x"}}))

    def test_enabled_passes_through_and_logs(self) -> None:
        self._config(enabled=True, model="multilingual")
        answers = {"q": {"type": "noul", "noul": 0.9, "confidence": 0.9}}
        agent = _FakeAgent(answers)
        with mock.patch.dict(sys.modules, {"laya": _fake_laya(agent)}):
            out = decision.decide(
                {"reply": "嗯"}, {"q": {"type": "noul", "instructions": "同意吗"}}, scene="confirm"
            )
        self.assertEqual(out, answers)
        self.assertEqual(len(agent.calls), 1)
        log_path = self._dir / "logs" / "decisions.jsonl"
        self.assertTrue(log_path.is_file())
        record = json.loads(log_path.read_text("utf-8").splitlines()[-1])
        self.assertEqual(record["scene"], "confirm")
        self.assertEqual(record["answers"]["q"]["noul"], 0.9)
        self.assertNotIn("probabilities", record["answers"]["q"])

    def test_force_bypasses_switch(self) -> None:
        self._config(enabled=False)
        agent = _FakeAgent({"q": {"type": "noul", "noul": 0.1, "confidence": 0.9}})
        with mock.patch.dict(sys.modules, {"laya": _fake_laya(agent)}):
            out = decision.decide("x", {"q": {"type": "noul", "instructions": "y"}}, force=True)
        self.assertIsNotNone(out)

    def test_enabled_does_not_preload_until_requested(self) -> None:
        self._config(enabled=True)
        with mock.patch.object(decision.threading, 'Thread') as thread:
            decision.preload_in_background()
        thread.assert_not_called()
        self.assertFalse(decision.get_engine().loaded)

    def test_explicit_preload_and_cpu_budget(self) -> None:
        self._config(enabled=True, preload=True)
        with mock.patch.object(decision.threading, 'Thread') as thread:
            decision.preload_in_background()
        thread.return_value.start.assert_called_once()
        with mock.patch.dict(sys.modules, {'laya': _fake_laya(_FakeAgent({}))}):
            self.assertTrue(decision.get_engine().preload())
        self._torch.set_num_threads.assert_called_once_with(2)
        self._torch.set_num_interop_threads.assert_called_once_with(2)

    def test_smaller_thread_budget_is_preserved(self) -> None:
        self._config(enabled=True)
        self._torch.get_num_threads.return_value = 1
        self._torch.get_num_interop_threads.return_value = 1
        with mock.patch.dict(sys.modules, {'laya': _fake_laya(_FakeAgent({}))}):
            self.assertTrue(decision.get_engine().preload())
        self._torch.set_num_threads.assert_not_called()
        self._torch.set_num_interop_threads.assert_not_called()

    def test_config_defaults(self) -> None:
        self._config(model="nonsense", device="AUTO")
        cfg = decision.load_decision_config()
        self.assertFalse(cfg["enabled"])
        self.assertEqual(cfg["model"], "multilingual")
        self.assertIsNone(cfg["device"])

    def test_env_override_forces_off_without_loading(self) -> None:
        self._config(enabled=True)
        with (
            mock.patch.dict(os.environ, {"PERSONAI_DECISION_ENABLED": "0"}),
            mock.patch.dict(sys.modules, {"laya": None}),
        ):
            self.assertFalse(decision.is_enabled())
            self.assertIsNone(decision.decide("嗯", {"q": {"type": "noul", "instructions": "x"}}))
        self.assertFalse(decision.get_engine().loaded)
        self.assertIsNone(decision.get_engine().load_error)

    def test_env_override_forces_on(self) -> None:
        self._config(enabled=False)
        with mock.patch.dict(os.environ, {"PERSONAI_DECISION_ENABLED": "1"}):
            self.assertTrue(decision.is_enabled())


if __name__ == "__main__":
    unittest.main()
