"""Prompt protocol resource and rendering tests."""
from __future__ import annotations

import unittest

from personai import prompt_protocols


class PromptProtocolsTest(unittest.TestCase):
    def test_all_required_protocols_are_packaged_and_non_empty(self) -> None:
        for name in prompt_protocols.PROTOCOL_NAMES:
            content = prompt_protocols.load_protocol(name)
            self.assertTrue(content.strip(), name)

    def test_unknown_protocol_and_missing_values_fail_clearly(self) -> None:
        with self.assertRaises(prompt_protocols.PromptProtocolError):
            prompt_protocols.load_protocol("unknown")
        with self.assertRaises(prompt_protocols.PromptProtocolError):
            prompt_protocols.render_protocol("base-agent", agent_role="worker")

    def test_coordinator_contract_keeps_output_format_last(self) -> None:
        prompt = prompt_protocols.build_coordinator_prompt(
            session_kind="discussion",
            session_id="session-1",
            objective="Choose the next Agent.",
            roster="- Reviewer (id=reviewer)",
            limits="At most 4 turns.",
            phase_rules="Stop when evidence is sufficient.",
            prior_knowledge="Earlier decision.",
            response_contract='Only JSON: {"next":"reviewer","reason":"risk"}',
        )

        self.assertIn("Agent Runtime Protocol", prompt)
        self.assertIn("Session ID：session-1", prompt)
        self.assertIn("Handoff Contract", prompt)
        self.assertIn("Earlier decision.", prompt)
        self.assertLess(prompt.index("Earlier decision."), prompt.index("## Output Contract"))
        self.assertTrue(prompt.endswith('Only JSON: {"next":"reviewer","reason":"risk"}'))

    def test_worker_contract_injects_profile_and_assignment(self) -> None:
        prompt = prompt_protocols.build_worker_prompt(
            session_kind="delegation",
            session_id="session-2",
            agent_name="Reviewer",
            work_profile="职责：Review risks.",
            objective="Ship a release.",
            peers="Planner",
            assignment="Review the release candidate.",
            prior_knowledge="No known blocker.",
            output_contract="Return blocking issues first.",
        )

        self.assertIn("职责：Review risks.", prompt)
        self.assertIn("Review the release candidate.", prompt)
        self.assertIn("不要扮演独立人格", prompt)
        self.assertTrue(prompt.endswith("Return blocking issues first."))

    def test_handoff_and_final_delivery_contracts_have_stable_ids(self) -> None:
        handoff = prompt_protocols.build_handoff_prompt(
            source_session_id="source-1",
            root_session_id="root-1",
            target_name="Executor",
        )
        final = prompt_protocols.build_final_delivery_contract(
            session_id="root-1",
            topic="Complete the task",
            delivery_kind="discussion",
            delivery_rule="Merge evidence.",
            output_contract="Return the final answer.",
        )

        self.assertIn("来源 Session：source-1", handoff)
        self.assertIn("根 Session：root-1", handoff)
        self.assertIn("目标 Agent：Executor", handoff)
        self.assertIn("主桌宠最终交付", final)
        self.assertIn("Session ID：root-1", final)
        self.assertTrue(final.endswith("Return the final answer."))


if __name__ == "__main__":
    unittest.main()
