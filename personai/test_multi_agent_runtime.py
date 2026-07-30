from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from personai import (
    agent_discussion_control_service,
    agent_sessions,
    delegation,
    discussion,
    members,
)
from personai.agent_collaboration import AgentTurnOutcome
from personai.agent_host import AgentHost
from personai.agent_runtime import RuntimeAdapterRegistry
from personai.agent_targets import AgentTargetCatalog
from personai.event_bus import get_event_bus


class _AutoHandle:
    provider_session_id = "provider-child"

    def __init__(self, events) -> None:
        self.events = events
        self.cancelled = False
        self.finished = False

    def start(self) -> None:
        self.events.on_started()
        self.events.on_delta("child ")
        self.events.on_delta("result")
        self.events.on_message("child result")
        self.finished = True
        self.events.on_finished("completed")

    def cancel(self) -> None:
        self.cancelled = True
        if not self.finished:
            self.finished = True
            self.events.on_finished("cancelled")

    def is_alive(self) -> bool:
        return not self.finished


class _AutoAdapter:
    runtime_kind = "chat_api"

    def __init__(self) -> None:
        self.requests = []

    def _make(self, request, events):
        self.requests.append(request)
        return _AutoHandle(events)

    def create(self, request, events):
        return self._make(request, events)

    def resume(self, request, events):
        return self._make(request, events)

    def send_input(self, _previous, request, events):
        return self._make(request, events)

    def cancel(self, handle):
        handle.cancel()


class _BlockingHandle(_AutoHandle):
    def __init__(self, events, started: threading.Event) -> None:
        super().__init__(events)
        self._started_event = started

    def start(self) -> None:
        self.events.on_started()
        self._started_event.set()


class _BlockingAdapter(_AutoAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.started = threading.Event()

    def _make(self, request, events):
        self.requests.append(request)
        return _BlockingHandle(events, self.started)


class MultiAgentRuntimeIntegrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old_data_dir = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name
        self.member = members.add_member("Builder", "Builds the requested result.")
        registry = RuntimeAdapterRegistry()
        self.adapter = _AutoAdapter()
        registry.register(self.adapter)
        self.host = AgentHost(
            target_catalog=AgentTargetCatalog(),
            runtime_registry=registry,
        )

    def tearDown(self) -> None:
        self.host.clear_runtime_bindings()
        if self._old_data_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_data_dir
        self._tmp.cleanup()

    def _host_patches(self):
        return (
            patch("personai.agent_host.get_agent_host", return_value=self.host),
            patch("personai.discussion_sessions.get_agent_host", return_value=self.host),
            patch("personai.agent_collaboration.get_agent_host", return_value=self.host),
        )

    def test_discussion_participant_runs_as_child_agent_session(self) -> None:
        finished = threading.Event()
        downstream = discussion.DiscussionEvents(on_finished=finished.set)
        host_patch, persistence_patch, child_patch = self._host_patches()
        with (
            host_patch,
            persistence_patch,
            child_patch,
            patch("personai.discussion.resolve_model_config", return_value=object()),
            patch(
                "personai.discussion.complete_chat",
                return_value="discussion summary",
            ),
        ):
            run = discussion.run_discussion(
                "Review architecture",
                [self.member],
                downstream,
                max_turns=1,
                workspace_id="workspace-1",
            )
            self.assertTrue(finished.wait(3.0))

        parent = agent_sessions.get_session(run.session_id)
        children = agent_sessions.list_child_sessions(run.session_id)

        self.assertEqual(parent["status"], "completed")
        self.assertEqual(len(children), 1)
        self.assertEqual(children[0]["kind"], "discussion-agent")
        self.assertEqual(children[0]["parent_session_id"], run.session_id)
        self.assertEqual(children[0]["root_session_id"], run.session_id)
        self.assertEqual(children[0]["workspace_id"], "workspace-1")
        self.assertEqual(children[0]["status"], "completed")
        self.assertEqual(self.adapter.requests[0].target["memberId"], self.member["id"])

    def test_delegation_worker_runs_as_child_agent_session(self) -> None:
        finished = threading.Event()
        downstream = discussion.DiscussionEvents(on_finished=finished.set)
        plan = (
            '{"plan":[{"member":"'
            + self.member["id"]
            + '","task":"Implement"}],"reason":"start"}'
        )
        host_patch, persistence_patch, child_patch = self._host_patches()
        with (
            host_patch,
            persistence_patch,
            child_patch,
            patch("personai.delegation.resolve_model_config", return_value=object()),
            patch(
                "personai.delegation.complete_chat",
                side_effect=[plan, "delegation summary"],
            ),
        ):
            run = delegation.run_delegation(
                "Implement feature",
                [self.member],
                downstream,
                max_steps=1,
                workspace_id="workspace-2",
            )
            self.assertTrue(finished.wait(3.0))

        parent = agent_sessions.get_session(run.session_id)
        children = agent_sessions.list_child_sessions(run.session_id)

        self.assertEqual(parent["status"], "completed")
        self.assertEqual(len(children), 1)
        self.assertEqual(children[0]["kind"], "delegation-agent")
        self.assertEqual(children[0]["parent_session_id"], run.session_id)
        self.assertEqual(children[0]["root_session_id"], run.session_id)
        self.assertEqual(children[0]["workspace_id"], "workspace-2")
        self.assertEqual(children[0]["status"], "completed")
        self.assertEqual(self.adapter.requests[0].target["memberId"], self.member["id"])

    def test_cancelling_parent_discussion_cancels_live_child_agent(self) -> None:
        blocking = _BlockingAdapter()
        registry = RuntimeAdapterRegistry()
        registry.register(blocking)
        self.host = AgentHost(
            target_catalog=AgentTargetCatalog(),
            runtime_registry=registry,
        )
        finished = threading.Event()
        downstream = discussion.DiscussionEvents(on_finished=finished.set)
        host_patch, persistence_patch, child_patch = self._host_patches()
        with (
            host_patch,
            persistence_patch,
            child_patch,
            patch("personai.discussion.resolve_model_config", return_value=object()),
        ):
            run = discussion.run_discussion(
                "Cancelable discussion",
                [self.member],
                downstream,
                max_turns=1,
            )
            self.assertTrue(blocking.started.wait(2.0))
            run.cancel()
            self.assertTrue(finished.wait(3.0))

        children = agent_sessions.list_child_sessions(run.session_id)
        self.assertEqual(agent_sessions.get_session(run.session_id)["status"], "cancelled")
        self.assertEqual(len(children), 1)
        self.assertEqual(children[0]["status"], "cancelled")

    def test_discussion_controls_apply_at_safe_checkpoint(self) -> None:
        first_started = threading.Event()
        release_first = threading.Event()
        finished = threading.Event()
        run_calls = []
        summary_calls = []

        def fake_member_agent(member, **kwargs):
            run_calls.append((member, kwargs))
            if len(run_calls) == 1:
                first_started.set()
                self.assertTrue(release_first.wait(3.0))
            return AgentTurnOutcome(
                session_id=f"child-{len(run_calls)}",
                turn_id=f"turn-{len(run_calls)}",
                target_id="target-1",
                status="completed",
                text=f"result-{len(run_calls)}",
            )

        def fake_complete(messages, **_kwargs):
            summary_calls.append(messages)
            return "controlled summary"

        downstream = discussion.DiscussionEvents(on_finished=finished.set)
        host_patch, persistence_patch, child_patch = self._host_patches()
        with (
            host_patch,
            persistence_patch,
            child_patch,
            patch(
                "personai.agent_discussion_control_service.get_agent_host",
                return_value=self.host,
            ),
            patch(
                "personai.discussion.resolve_model_config",
                return_value=object(),
            ),
            patch(
                "personai.discussion.resolve_model_config_by_id",
                return_value=None,
            ),
            patch(
                "personai.discussion.run_member_agent",
                side_effect=fake_member_agent,
            ),
            patch(
                "personai.discussion.complete_chat",
                side_effect=fake_complete,
            ),
        ):
            run = discussion.run_discussion(
                "Review controlled architecture",
                [self.member],
                downstream,
                max_turns=1,
            )
            self.assertTrue(first_started.wait(2.0))
            instruction = agent_discussion_control_service.append_instruction(
                run.session_id,
                "总结时重点比较迁移风险",
                target="coordinator",
                client_submit_id="instruction-safe-point",
            )
            pause = agent_discussion_control_service.pause_session(
                run.session_id,
                client_submit_id="pause-safe-point",
            )
            self.assertTrue(instruction["ok"])
            self.assertTrue(pause["ok"])
            self.assertEqual(
                agent_sessions.get_session(run.session_id)["status"],
                "pausing",
            )

            release_first.set()
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                if agent_sessions.get_session(run.session_id)["status"] == "paused":
                    break
                time.sleep(0.02)
            self.assertEqual(
                agent_sessions.get_session(run.session_id)["status"],
                "paused",
            )

            retry = agent_discussion_control_service.retry_agent(
                run.session_id,
                self.member["id"],
                client_submit_id="retry-safe-point",
            )
            reconverge = agent_discussion_control_service.reconverge_session(
                run.session_id,
                client_submit_id="reconverge-safe-point",
            )
            resume = agent_discussion_control_service.resume_session(
                run.session_id,
                client_submit_id="resume-safe-point",
            )
            self.assertTrue(retry["ok"])
            self.assertTrue(reconverge["ok"])
            self.assertTrue(resume["ok"])
            self.assertTrue(finished.wait(3.0))

        session = agent_sessions.get_session(run.session_id)
        messages = agent_sessions.list_messages(run.session_id)
        commands = agent_sessions.list_session_commands(run.session_id)
        event_types = {
            item["type"]
            for item in get_event_bus().recent(limit=100)
        }

        self.assertEqual(session["status"], "completed")
        self.assertEqual(len(run_calls), 2)
        self.assertEqual(
            [item["kind"] for item in messages],
            ["moderator", "speaker", "instruction", "speaker", "summary"],
        )
        self.assertEqual(
            {item["status"] for item in commands},
            {"completed"},
        )
        self.assertIn("总结时重点比较迁移风险", summary_calls[-1][-1]["content"])
        self.assertTrue(
            {
                "discussion.paused",
                "discussion.resumed",
                "discussion.agent.retrying",
                "discussion.reconverging",
            }.issubset(event_types)
        )

    def test_delegation_controls_apply_at_safe_checkpoint(self) -> None:
        first_started = threading.Event()
        release_first = threading.Event()
        finished = threading.Event()
        run_calls = []
        complete_calls = []
        plan = (
            '{"plan":[{"member":"'
            + self.member["id"]
            + '","task":"Implement"}],"reason":"start"}'
        )

        def fake_member_agent(member, **kwargs):
            run_calls.append((member, kwargs))
            if len(run_calls) == 1:
                first_started.set()
                self.assertTrue(release_first.wait(3.0))
            return AgentTurnOutcome(
                session_id=f"child-{len(run_calls)}",
                turn_id=f"turn-{len(run_calls)}",
                target_id="target-1",
                status="completed",
                text=f"result-{len(run_calls)}",
            )

        def fake_complete(messages, **_kwargs):
            complete_calls.append(messages)
            if len(complete_calls) == 1:
                return plan
            return "controlled delegation summary"

        downstream = discussion.DiscussionEvents(on_finished=finished.set)
        host_patch, persistence_patch, child_patch = self._host_patches()
        with (
            host_patch,
            persistence_patch,
            child_patch,
            patch(
                "personai.agent_discussion_control_service.get_agent_host",
                return_value=self.host,
            ),
            patch(
                "personai.delegation.resolve_model_config",
                return_value=object(),
            ),
            patch(
                "personai.delegation.run_member_agent",
                side_effect=fake_member_agent,
            ),
            patch(
                "personai.delegation.complete_chat",
                side_effect=fake_complete,
            ),
        ):
            run = delegation.run_delegation(
                "Implement controlled feature",
                [self.member],
                downstream,
                max_steps=1,
            )
            self.assertTrue(first_started.wait(2.0))
            instruction = agent_discussion_control_service.append_instruction(
                run.session_id,
                "总结时重点说明回滚方案",
                target="coordinator",
                client_submit_id="delegation-instruction-safe-point",
            )
            pause = agent_discussion_control_service.pause_session(
                run.session_id,
                client_submit_id="delegation-pause-safe-point",
            )
            self.assertTrue(instruction["ok"])
            self.assertTrue(pause["ok"])
            self.assertEqual(
                agent_sessions.get_session(run.session_id)["status"],
                "pausing",
            )

            release_first.set()
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                if agent_sessions.get_session(run.session_id)["status"] == "paused":
                    break
                time.sleep(0.02)
            self.assertEqual(
                agent_sessions.get_session(run.session_id)["status"],
                "paused",
            )

            retry = agent_discussion_control_service.retry_agent(
                run.session_id,
                self.member["id"],
                client_submit_id="delegation-retry-safe-point",
            )
            reconverge = agent_discussion_control_service.reconverge_session(
                run.session_id,
                client_submit_id="delegation-reconverge-safe-point",
            )
            resume = agent_discussion_control_service.resume_session(
                run.session_id,
                client_submit_id="delegation-resume-safe-point",
            )
            self.assertTrue(retry["ok"])
            self.assertTrue(reconverge["ok"])
            self.assertTrue(resume["ok"])
            self.assertTrue(finished.wait(3.0))

        session = agent_sessions.get_session(run.session_id)
        messages = agent_sessions.list_messages(run.session_id)
        commands = agent_sessions.list_session_commands(run.session_id)
        event_types = {
            item["type"]
            for item in get_event_bus().recent(limit=100)
        }

        self.assertEqual(session["status"], "completed")
        self.assertEqual(len(run_calls), 2)
        self.assertEqual(
            [item["kind"] for item in messages],
            [
                "moderator",
                "moderator",
                "speaker",
                "instruction",
                "moderator",
                "speaker",
                "summary",
            ],
        )
        self.assertEqual(
            {item["status"] for item in commands},
            {"completed"},
        )
        self.assertIn(
            "总结时重点说明回滚方案",
            complete_calls[-1][-1]["content"],
        )
        self.assertTrue(
            {
                "discussion.paused",
                "discussion.resumed",
                "discussion.agent.retrying",
                "discussion.reconverging",
            }.issubset(event_types)
        )


if __name__ == "__main__":
    unittest.main()
