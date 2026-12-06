"""QQ ingress isolation, durable receipts and real Host integration (no API calls)."""
from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from personai.agent import sessions as agent_sessions
from personai.agent.host import AgentHost
from personai.prompts.assistant_identity import ASSISTANT_TARGET_ID
from personai.agent.harness import HarnessController, HarnessRuntime
from personai.channels.conversation_bridge import ConversationBridge
from personai.agent.runtime import RuntimeAdapterRegistry
# The official plugins live outside the personai package since decision
# 0014; load them from the source tree under personai_official.
from personai.plugins.official import load_sources_for_development  # noqa: E402

load_sources_for_development()
from personai_official.qq.channel import PrivateMessage, QQRouter, QQSettings, QQStore, load_qq_settings, parse_private_message, save_qq_settings
from personai.agent.runtimes.chat_api import ChatApiRuntimeAdapter


def settings():
    return QQSettings(True, 'ws://127.0.0.1:3001', '1234567', '7654321', 'test-token-for-local-qq')


def incoming(text='你好', mid='1', **overrides):
    return {'post_type':'message', 'message_type':'private', 'self_id':1234567, 'user_id':7654321,
            'message_id':mid, 'message':[{'type':'text','data':{'text':text}}], **overrides}


def setUpModule():
    from unittest.mock import patch
    from personai_official.qq.channel import QQRouter
    unittest.enterModuleContext(patch.multiple(QQRouter, private_window=(0, 0), group_window=(0, 0)))


class QQChannelTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        # QQ turns are assembled and checked by the running builtin.qq plugin
        # (decisions 0013, 0014); register its channel as the plugin's start does.
        from personai.channels import plugin_channels
        from personai_official.qq.turns import plugin_channel
        self.addCleanup(plugin_channels.register_channel(plugin_channel()))
        self.env = patch.dict(os.environ, {'PERSONAI_DATA_DIR':self.temp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.store = QQStore()
        self.config = settings()

    def test_private_sender_bot_and_segment_validation(self):
        self.assertEqual(parse_private_message(incoming(), self.config).text, '你好')
        for bad in [incoming(user_id=1111111), incoming(self_id=1111111), incoming(message_type='group'),
                    incoming(post_type='message_sent'), incoming(message_id=''), {}, None]:
            self.assertIsNone(parse_private_message(bad, self.config))
        self.assertTrue(parse_private_message(incoming(message=[{'type':'image','data':{'url':'file://private'}}]), self.config).unsupported)
        self.assertTrue(parse_private_message(incoming(message='[CQ:image,file=x]'), self.config).unsupported)
        value = incoming(message=[{'type':'reply','data':{'id':'1'}}, {'type':'text','data':{'text':'继续'}}])
        self.assertEqual(parse_private_message(value, self.config).text, '继续')
        self.assertIsNone(parse_private_message(incoming(time=time.time()-90000), self.config))
        self.assertIsNone(parse_private_message(incoming(time=float('nan')), self.config))
        self.assertIsNotNone(parse_private_message(incoming(time=time.time()), self.config))

    def test_only_loopback_no_embedded_credentials(self):
        settings().validate()
        for url in ['ws://example.com:3001', 'ws://192.168.1.1:3001', 'ws://127.0.0.1:3001?token=x',
                    'ws://user:pass@127.0.0.1:3001', 'http://127.0.0.1:3001', 'ws://[bad', 'ws://127.0.0.1:99999']:
            with self.subTest(url=url), self.assertRaises(ValueError):
                QQSettings(True, url, self.config.bot_id, self.config.owner_id, self.config.token).validate()
        self.assertNotIn(self.config.token, repr(self.config))

    @unittest.skipUnless(os.name == 'nt', 'Windows credential persistence')
    def test_saved_token_is_protected_and_blank_keeps_it(self):
        with patch('personai_official.qq.channel.protect_secret', return_value='encrypted-only') as encrypt, patch(
            'personai_official.qq.channel.unprotect_secret', return_value=self.config.token), patch.dict(os.environ, {'PERSONAI_QQ_ACCESS_TOKEN':''}):
            save_qq_settings(self.config, new_token=self.config.token)
            raw = (Path(self.temp.name) / 'qq-channel.json').read_text('utf-8')
            self.assertNotIn(self.config.token, raw)
            self.assertIn('encrypted-only', raw)
            save_qq_settings(self.config)
            encrypt.assert_called_once()
            self.assertEqual(load_qq_settings().token, self.config.token)
            self.assertEqual(load_qq_settings(with_token=False).token, '')

    def test_invalid_config_does_not_overwrite_saved_settings(self):
        path = Path(self.temp.name) / 'qq-channel.json'
        with self.assertRaises(ValueError):
            save_qq_settings(QQSettings(True, 'ws://example.com:1'), new_token='x')
        self.assertFalse(path.exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows DPAPI')
    def test_real_dpapi_roundtrip_in_temporary_directory(self):
        with patch.dict(os.environ, {'PERSONAI_QQ_ACCESS_TOKEN':''}):
            save_qq_settings(self.config, new_token=self.config.token)
            self.assertEqual(load_qq_settings().token, self.config.token)
            self.assertNotIn(self.config.token, (Path(self.temp.name)/'qq-channel.json').read_text('utf-8'))

    def test_dedup_is_durable_and_partitioned_by_peer(self):
        message = parse_private_message(incoming(), self.config)
        self.assertTrue(self.store.claim(message))
        again = QQStore(self.store.path)
        self.assertFalse(again.claim(message))
        self.assertTrue(again.claim(PrivateMessage(message.bot_id, '9999999', message.message_id, 'x')))
        self.store.bind(message, 'one')
        self.assertEqual(again.binding(message.bot_id, message.peer_id), 'one')
        self.assertEqual(again.binding(message.bot_id, '9999999'), '')

    def test_outbox_splits_dedups_and_does_not_replay_ambiguous_sends(self):
        self.store.enqueue('1234567','7654321','one','甲'*4000)
        self.store.enqueue('1234567','7654321','one','甲'*4000)
        # 去重后只有一次入队（同一 id）；单条超长时仍切分发送
        self.assertEqual(self.store.queued_count('1234567','7654321'), 1)
        row = self.store.pending('1234567','7654321')
        self.store.delivery(row['seq'], 'sending')
        self.store.recover()
        with self.store.connect() as conn:
            self.assertEqual(conn.execute('SELECT state FROM outbox WHERE seq=?', (row['seq'],)).fetchone()[0], 'uncertain')
        # 唯一一条已 uncertain：不再有 pending 可发（ambiguous 不重放）
        self.assertIsNone(self.store.pending('1234567','7654321'))
        self.assertIsNone(self.store.pending('1234567','1111111'))

    def _router_with_host(self, stream):
        registry = RuntimeAdapterRegistry()
        registry.register(ChatApiRuntimeAdapter(stream_fn=stream, resolve_default=lambda _: object(), tools_enabled=False))
        host = AgentHost(runtime_registry=registry)
        self.addCleanup(host.clear_runtime_bindings)
        router = QQRouter(self.config, self.store, bridge=ConversationBridge(channel='qq',
            workspace_id=f'qq:{self.config.bot_id}:{self.config.owner_id}',
            harness=HarnessRuntime(controller=HarnessController(host=host))))
        self.addCleanup(router.close)
        return router, host

    def test_real_host_multi_turn_same_pet_and_single_execution(self):
        seen = []
        def stream(messages, **kwargs):
            seen.append(messages)
            return '桌宠回复'
        router, host = self._router_with_host(stream)
        with patch('personai.prompts.service.build_conversation_prompt', return_value='same pet identity'):
            message = parse_private_message(incoming(), self.config)
            router.handle(message)
            sid = self.store.binding(message.bot_id, message.peer_id)
            turn = agent_sessions.list_turns(sid)[-1]
            result = host.wait_for_turn(turn['id'], timeout=3)
            self.assertTrue(result['ok'], result)
            deadline = time.monotonic() + 3
            while host.has_runtime(sid) and time.monotonic() < deadline:
                time.sleep(0.01)
            router.handle(message)
            router.handle(parse_private_message(incoming('继续', '2'), self.config))
            turn = agent_sessions.get_turn_by_client_submit_id(sid, 'qq:' + parse_private_message(incoming('继续','2'), self.config).key)
            self.assertTrue(host.wait_for_turn(turn['id'], timeout=3)['ok'])
            deadline = time.monotonic() + 3
            while host.has_runtime(sid) and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0][0]['content'], 'same pet identity')
        self.assertTrue(any(m['content'] == '桌宠回复' for m in seen[1]))
        self.assertEqual(len(agent_sessions.list_sessions(limit=20)), 1)
        self.assertEqual(self.store.queued_count(message.bot_id, message.peer_id), 2)
        router.handle(parse_private_message(incoming('/新对话', '3'), self.config))
        self.assertEqual(self.store.binding(message.bot_id, message.peer_id), '')
        self.assertIsNotNone(host.get_session(sid))

    def test_unauthorized_cannot_invoke_even_when_router_called_directly(self):
        host = Mock()
        router = QQRouter(self.config, self.store, bridge=ConversationBridge(channel='qq',
            workspace_id=f'qq:{self.config.bot_id}:{self.config.owner_id}',
            harness=HarnessRuntime(controller=HarnessController(host=host))))
        router.handle(PrivateMessage('1234567', '1111111', '1', '/停止'))
        host.cancel_session.assert_not_called()
        host.start_agent.assert_not_called()

    def test_busy_and_stop_use_bound_session_only(self):
        host = Mock()
        host.get_session.return_value = {'id':'bound','status':'running', 'kind':'chat',
            'agent_target_id': ASSISTANT_TARGET_ID,
            'workspace_id':f'qq:{self.config.bot_id}:{self.config.owner_id}'}
        host.get_harness_spec.return_value = {'conversation':{'channel':'qq'}}
        host.has_runtime.return_value = True
        host.cancel_session.return_value = {'ok':True}
        router = QQRouter(self.config, self.store, bridge=ConversationBridge(channel='qq',
            workspace_id=f'qq:{self.config.bot_id}:{self.config.owner_id}',
            harness=HarnessRuntime(controller=HarnessController(host=host))))
        msg = parse_private_message(incoming(), self.config)
        self.store.bind(msg, 'bound')
        router.handle(msg)
        host.send_input.assert_not_called()
        router.handle(parse_private_message(incoming('/停止', '2'), self.config))
        host.cancel_session.assert_called_once_with('bound')
        router.handle(parse_private_message(incoming('/停止 other-session', '3'), self.config))
        self.assertEqual(host.cancel_session.call_count, 1)

    def test_confirmation_is_not_auto_approved_or_exposed_as_arguments(self):
        host = Mock()
        def start(*args, **kwargs):
            callbacks = kwargs['events']
            callbacks.on_interaction({'type':'confirmation', 'status':'waiting', 'interactionId':'approval',
                'action':{'password':'should-not-forward'}})
            callbacks.on_message('final')
            callbacks.on_finished('completed')
            return {'sessionId':'bound','turnId':'turn'}
        host.start_agent.side_effect = start
        router = QQRouter(self.config, self.store, bridge=ConversationBridge(channel='qq',
            workspace_id=f'qq:{self.config.bot_id}:{self.config.owner_id}',
            harness=HarnessRuntime(controller=HarnessController(host=host))))
        router.handle(parse_private_message(incoming(), self.config))
        host.respond_to_interaction.assert_not_called()
        row = self.store.pending(self.config.bot_id, self.config.owner_id)
        self.assertIn('桌宠空间', row['content'])
        self.assertNotIn('should-not-forward', row['content'])

    def test_model_errors_are_not_forwarded(self):
        host = Mock()
        host.start_agent.side_effect = RuntimeError('secret-key https://private.example')
        router = QQRouter(self.config, self.store, bridge=ConversationBridge(channel='qq',
            workspace_id=f'qq:{self.config.bot_id}:{self.config.owner_id}',
            harness=HarnessRuntime(controller=HarnessController(host=host))))
        router.handle(parse_private_message(incoming(), self.config))
        row = self.store.pending(self.config.bot_id, self.config.owner_id)
        self.assertNotIn('secret-key', row['content'])
        self.assertNotIn('private.example', row['content'])

    def test_closed_router_accepts_final_result_but_not_new_requests(self):
        host = Mock()
        callbacks = []
        def start(*args, **kwargs):
            callbacks.append(kwargs['events'])
            return {'sessionId':'bound', 'turnId':'turn'}
        host.start_agent.side_effect = start
        router = QQRouter(self.config, self.store, bridge=ConversationBridge(channel='qq',
            workspace_id=f'qq:{self.config.bot_id}:{self.config.owner_id}',
            harness=HarnessRuntime(controller=HarnessController(host=host))))
        router.handle(parse_private_message(incoming(), self.config))
        router.close()
        router.handle(parse_private_message(incoming('new request', '2'), self.config))
        callbacks[0].on_message('late completed reply')
        callbacks[0].on_finished('completed')
        recovered = QQStore(self.store.path)
        recovered.recover()
        self.assertEqual(recovered.pending(self.config.bot_id, self.config.owner_id)['content'], 'late completed reply')
        self.assertEqual(host.start_agent.call_count, 1)
        host.send_input.assert_not_called()

    def test_environment_token_wins_without_decrypting_or_opening_settings_ui(self):
        with patch.dict(os.environ, {'PERSONAI_QQ_ACCESS_TOKEN':self.config.token}), patch(
                'personai_official.qq.channel.unprotect_secret') as decrypt:
            self.assertEqual(load_qq_settings().token, self.config.token)
            self.assertEqual(load_qq_settings(with_token=False).token, '')
            decrypt.assert_not_called()


if __name__ == '__main__':
    unittest.main()
