"""Qt input -> shared Host -> Qt reply integration, with no real audio or API."""
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication
from personai.agent.host import AgentHost
from personai.agent.runtime import RuntimeAdapterRegistry
from personai.desktop.chat_panel import ChatPanel
from personai.agent.conversation import ConversationService
from personai.desktop.conversation import DesktopConversation
from personai.agent.runtimes.chat_api import ChatApiRuntimeAdapter


class DesktopChatUiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, {'PERSONAI_DATA_DIR': temp.name})
        env.start()
        self.addCleanup(env.stop)
        for target, value in (
            ('personai.desktop.chat_panel.load_app_config', {'speechInputEnabled': False}),
            ('personai.prompt_builder.build_system_prompt', 'current persona'),
            ('personai.desktop.chat_panel.ChatPanel._extract_memory_async', None),
        ):
            stub = patch(target, return_value=value)
            stub.start()
            self.addCleanup(stub.stop)
        self.panel = ChatPanel()
        self.addCleanup(self.panel.deleteLater)
        self.addCleanup(self.panel.shutdown)

    def attach(self, stream):
        registry = RuntimeAdapterRegistry()
        registry.register(ChatApiRuntimeAdapter(stream_fn=stream,
            resolve_default=lambda _: object(), tools_enabled=False))
        host = AgentHost(runtime_registry=registry)
        self.addCleanup(host.clear_runtime_bindings)
        self.panel._conversation = DesktopConversation(service=ConversationService(host=host))
        return host

    def until(self, condition):
        deadline = time.monotonic() + 5
        while not condition() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        self.app.processEvents()
        self.assertTrue(condition())

    def test_typing_streams_to_bubble_and_tts_without_opening_microphone(self):
        requests, spoken, emotions = [], [], []
        def stream(messages, **kwargs):
            requests.append(messages)
            kwargs['on_delta']('[开心] ')
            kwargs['on_delta']('hello')
            return '[开心] hello'
        host = self.attach(stream)
        self.panel.set_emotion_enabled(True)
        self.panel.reply_finished.connect(spoken.append)
        self.panel.emotion_detected.connect(emotions.append)
        for text in ('hi', 'next'):
            self.panel.input.setPlainText(text)
            self.panel._send()
            self.until(lambda: not self.panel._busy)
        self.assertEqual(spoken, ['hello', 'hello'])
        self.assertEqual(emotions, ['开心', '开心'])
        self.assertEqual(self.panel._messages[-1]['content'], 'hello')
        self.assertTrue(self.panel._text_input_active)
        self.assertIsNone(self.panel._speech_input)
        self.assertIn('hello', str(requests[1]))
        sid = self.panel._conversation.session_id
        self.assertEqual(host.get_session(sid)['status'], 'completed')
        self.panel._clear_messages()
        self.assertEqual(self.panel._conversation.session_id, '')
        self.assertEqual(self.panel._messages, [])
        self.assertIsNotNone(host.get_session(sid))

    def test_shutdown_cancels_the_owned_host_turn(self):
        entered, exited = threading.Event(), threading.Event()
        def stream(messages, **kwargs):
            entered.set()
            deadline = time.monotonic() + 5
            while not kwargs['should_stop']() and time.monotonic() < deadline:
                time.sleep(0.01)
            exited.set()
            return 'late response'
        host = self.attach(stream)
        self.panel.input.setPlainText('slow request')
        self.panel._send()
        self.until(entered.is_set)
        self.panel.shutdown()
        self.until(exited.is_set)
        self.until(lambda: bool(self.panel._conversation.session_id) and
                   not host.has_runtime(self.panel._conversation.session_id))
        self.assertEqual(host.get_session(self.panel._conversation.session_id)['status'], 'cancelled')



if __name__ == '__main__':
    unittest.main()
