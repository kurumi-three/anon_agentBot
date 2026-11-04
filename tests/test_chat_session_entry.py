"""新对话入口：单行输入直接开 chat 会话，不经过任务委托表单。

对应「必须执行任务才能创建会话」这个问题：对话不建任务契约、不进委托箱、
不要求验收，但和「发起委托」共用同一个 Host 与同一份会话历史。
"""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from personai.agent.harness import (
    MAX_CONVERSATION_CHARS,
    HarnessRuntime,
    HarnessSpec,
    normalize_conversation_input,
)
from personai.agent.host import AgentHost
from personai.agent.runtime import RuntimeEvents
from personai.agent.session_service import acceptance_state
from personai.common.log import close_file_handlers


class NormalizeConversationInputTest(unittest.TestCase):
    def test_keeps_content_and_trims_surrounding_space(self) -> None:
        self.assertEqual(
            normalize_conversation_input('  帮我看看这个仓库 \n'), '帮我看看这个仓库',
        )

    def test_rejects_empty_input_before_anything_is_persisted(self) -> None:
        for blank in ('', '   ', '\n\t '):
            with self.subTest(blank=blank):
                with self.assertRaisesRegex(ValueError, '请先输入内容'):
                    normalize_conversation_input(blank)

    def test_rejects_oversized_input_and_names_the_actual_length(self) -> None:
        too_long = 'x' * (MAX_CONVERSATION_CHARS + 1)
        with self.assertRaisesRegex(ValueError, str(MAX_CONVERSATION_CHARS + 1)):
            normalize_conversation_input(too_long)

    def test_accepts_input_exactly_at_the_limit(self) -> None:
        content = 'x' * MAX_CONVERSATION_CHARS
        self.assertEqual(len(normalize_conversation_input(content)), MAX_CONVERSATION_CHARS)


class StartConversationTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        # Windows 上打开着的日志句柄会阻止删除数据目录。
        self.addCleanup(close_file_handlers)
        self.enterContext(patch.dict(os.environ, {'PERSONAI_DATA_DIR': temp.name}))
        self.host = AgentHost()
        self.enterContext(patch('personai.agent.host._default_host', self.host))
        self.addCleanup(self.host.clear_runtime_bindings)
        self.runtime = HarnessRuntime()
        self.calls: list[tuple[str, dict]] = []

    def _record(self, target_id: str, **kwargs):
        self.calls.append((target_id, kwargs))
        return {'sessionId': 'session-chat-1', 'turnId': 'turn-chat-1'}

    def test_creates_a_chat_session_with_no_task_contract(self) -> None:
        with patch.object(self.host, 'start_agent', self._record):
            result = self.runtime.start_conversation('帮我看看这个仓库')

        self.assertEqual(result['sessionId'], 'session-chat-1')
        target_id, kwargs = self.calls[0]
        self.assertTrue(target_id)
        self.assertEqual(kwargs['kind'], 'chat')
        self.assertNotIn('task_contract', kwargs)
        self.assertEqual(kwargs['content'], '帮我看看这个仓库')
        self.assertTrue(kwargs['title'].startswith('桌面聊天'))

    def test_never_opens_a_plan_gate(self) -> None:
        with patch.object(self.host, 'start_agent', self._record):
            self.runtime.start_conversation('随便聊聊')

        _, kwargs = self.calls[0]
        self.assertNotIn('plan_first', kwargs)
        self.assertNotIn('approved_plan', kwargs)

    def test_empty_input_is_rejected_before_the_host_is_touched(self) -> None:
        with patch.object(self.host, 'start_agent', self._record):
            with self.assertRaisesRegex(ValueError, '请先输入内容'):
                self.runtime.start_conversation('   ')

        self.assertEqual(self.calls, [])

    def test_delegation_still_creates_a_task_session(self) -> None:
        """「发起委托」不能被对话入口顺手改掉：它仍然是 kind='task'。"""
        with patch.object(self.host, 'start_agent', self._record):
            self.runtime.start(HarnessSpec(objective='Review'), runtime_events=RuntimeEvents())

        _, kwargs = self.calls[0]
        self.assertEqual(kwargs['kind'], 'task')


class ChatSessionAcceptanceTest(unittest.TestCase):
    """对话不显示验收状态，委托仍然要等判定。"""

    def test_chat_sessions_never_show_acceptance(self) -> None:
        self.assertEqual(acceptance_state({'status': 'completed', 'kind': 'chat'}), '')

    def test_task_sessions_still_need_a_verdict(self) -> None:
        self.assertEqual(acceptance_state({'status': 'completed', 'kind': 'task'}), 'pending')


class WorkspaceChoiceTest(unittest.TestCase):
    """工作区选择：换完当场生效，不是只改了一个配置文件。"""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(close_file_handlers)
        self.enterContext(patch.dict(os.environ, {'PERSONAI_DATA_DIR': temp.name}))
        self.project = tempfile.TemporaryDirectory()
        self.addCleanup(self.project.cleanup)
        from personai.tools.registry import invalidate_default_registry
        self.addCleanup(invalidate_default_registry)

    def test_reports_the_configured_root_and_scope(self) -> None:
        from personai.desktop.task_window import workspace_info_payload

        info = workspace_info_payload()
        self.assertTrue(info['ok'])
        self.assertTrue(info['root'])
        self.assertEqual(info['name'], os.path.basename(info['root'].rstrip('\\/')))
        self.assertIn(info['readScope'], {'workspace', 'anywhere'})

    def test_choosing_a_root_changes_what_the_tools_actually_use(self) -> None:
        from personai.desktop.task_window import apply_workspace_root
        from personai.tools.policy import load_tools_config

        info = apply_workspace_root(self.project.name)
        # 临时目录会带 8.3 短名，比字串会假失败；这里比的是同一个目录。
        self.assertTrue(os.path.samefile(info['root'], self.project.name))
        # 关键断言：工具配置真的换了根，而不只是配置里存了个字串。
        self.assertTrue(os.path.samefile(str(load_tools_config().workspace_root), self.project.name))

    def test_a_missing_directory_is_refused(self) -> None:
        from personai.desktop.task_window import apply_workspace_root

        missing = os.path.join(self.project.name, 'no-such-dir')
        with self.assertRaisesRegex(ValueError, '工具工作区根目录'):
            apply_workspace_root(missing)

    def test_a_refused_change_leaves_the_old_root_in_place(self) -> None:
        from personai.desktop.task_window import apply_workspace_root, workspace_info_payload

        before = workspace_info_payload()['root']
        with self.assertRaises(ValueError):
            apply_workspace_root(os.path.join(self.project.name, 'nope'))
        self.assertEqual(workspace_info_payload()['root'], before)


if __name__ == '__main__':
    unittest.main()
