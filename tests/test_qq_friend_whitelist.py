# -*- coding: utf-8 -*-
"""QQ 好友白名单：权限分级、记忆隔离、会话隔离。"""
from __future__ import annotations
from personai.tools.capabilities import ToolCapabilities, path_read, study_read, document_write

import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

# The official plugins live outside the personai package since decision
# 0014; load them from the source tree under personai_official.
from personai.plugins.official import load_sources_for_development  # noqa: E402

load_sources_for_development()
from personai_official.qq import turns as qq_tools
from personai_official.qq.channel import (
    QQSettings, QQStore, QQRouter, parse_private_message, _parse_friend_ids,
)


def _assembly_input(conversation, *, tools_enabled=None):
    from personai.agent.turn_assembly import AssemblyInput
    from personai.tools.policy import ToolsConfig
    from personai.tools.registry import ToolRegistry
    return AssemblyInput(conversation=conversation, target=None, approval_available=True,
                         tools_enabled=tools_enabled, load_registry=ToolRegistry,
                         load_tools_config=lambda: ToolsConfig(enabled=True))


def settings_with_friends(*friends: str) -> QQSettings:
    return QQSettings(True, 'ws://127.0.0.1:3001', '1234567', '7654321', 'tok', friends)


def incoming(text='你好', mid='1', user_id=7654321):
    return {'post_type': 'message', 'message_type': 'private', 'self_id': 1234567,
            'user_id': user_id, 'message_id': mid, 'time': time.time(),
            'message': [{'type': 'text', 'data': {'text': text}}]}


def setUpModule():
    from unittest.mock import patch
    from personai_official.qq.channel import QQRouter
    unittest.enterModuleContext(patch.multiple(QQRouter, private_window=(0, 0), group_window=(0, 0)))


class FriendWhitelistTests(unittest.TestCase):
    def test_allowed_peers_dedupes_and_excludes_bot(self):
        s = settings_with_friends('1111111', '1111111', '7654321', '1234567', '')
        self.assertEqual(s.allowed_peers, ('7654321', '1111111'))

    def test_parse_accepts_owner_and_friends_only(self):
        s = settings_with_friends('1111111', '2222222')
        self.assertIsNotNone(parse_private_message(incoming(), s))                     # 主人
        self.assertIsNotNone(parse_private_message(incoming(user_id=1111111), s))      # 好友1
        self.assertIsNotNone(parse_private_message(incoming(user_id=2222222), s))      # 好友2
        self.assertIsNone(parse_private_message(incoming(user_id=9999999), s))         # 陌生人
        self.assertIsNone(parse_private_message(incoming(user_id=1234567), s))         # 机器人自己

    def test_parse_friend_ids_from_config_formats(self):
        self.assertEqual(_parse_friend_ids('1111111,2222222'), ('1111111', '2222222'))
        self.assertEqual(_parse_friend_ids('1111111，2222222\n3333333'), ('1111111', '2222222', '3333333'))
        self.assertEqual(_parse_friend_ids(['1111111', 'x', '  ']), ('1111111',))
        self.assertEqual(_parse_friend_ids(None), ())

    def test_router_uses_per_peer_bridge(self):
        store_bridges = []
        def factory(peer):
            class FakeBridge:
                def __init__(self, p):
                    self.peer = p
                def get_session(self, sid):
                    return None
                def is_busy(self, sid):
                    return False
                def submit(self, content, **kw):
                    store_bridges.append(self.peer)
                    return {'sessionId': 's-' + self.peer, 'turnId': 't'}
            return FakeBridge(peer)
        store = QQStore(Path(tempfile.mkdtemp(prefix='qqw-')) / 'qq.db')
        s = settings_with_friends('1111111')
        router = QQRouter(s, store, bridge=factory)
        router.handle(parse_private_message(incoming(), s))
        router.handle(parse_private_message(incoming(mid='2', user_id=1111111), s))
        # 主人和好友各自拿到自己的 bridge（会话命名空间隔离）
        self.assertEqual(store_bridges, ['7654321', '1111111'])
        self.assertEqual(store.binding('1234567', '7654321'), 's-7654321')
        self.assertEqual(store.binding('1234567', '1111111'), 's-1111111')


class FriendRestrictionTests(unittest.TestCase):
    def test_friend_scope_isolated_in_memory_recall(self):
        from personai.memory.recall import _scope
        # 主人：正常 qq 命名空间
        ch, scope = _scope({'workspace_id': 'qq:1234567:7654321'}, {'channel': 'qq'})
        self.assertEqual(scope, 'qq:1234567:7654321')
        # 好友：独立命名空间，主人的记忆不可见
        ch, scope = _scope({'workspace_id': 'qq:1234567:1111111'},
                           {'channel': 'qq', 'senderId': '1111111'})
        self.assertEqual(scope, 'qq-friend:1111111')

    def test_friend_tools_disabled_at_runtime(self):
        from personai_official.qq import channel as qq_channel
        from personai_official.qq.channel import QQSettings

        # 即使全局工具开着，未配置 friendTools 的好友也是纯聊天。
        friend = _assembly_input({'channel': 'qq', 'senderId': '1111111'}, tools_enabled=True)
        empty = QQSettings(True, 'ws://127.0.0.1:3001', '1', '2', '', (), ())
        with unittest.mock.patch.object(qq_channel, 'load_qq_settings', return_value=empty):
            self.assertFalse(qq_tools.use_tools(friend))
        self.assertTrue(qq_tools.use_tools(_assembly_input({'channel': 'qq'}, tools_enabled=True)))

    def test_friend_prompt_has_restricted_identity(self):
        from personai.prompts.prompt_builder import build_system_prompt
        friend = build_system_prompt(user_message='x', channel='qq', sender_id='1111111')
        self.assertIn('非主人本人', friend)
        # 身份块必有工具边界声明（无配置→「不读取本地文件」；有配置→
        # 「不能读取本地文件」）；测试机的真实配置两种都可能出现
        self.assertTrue('不读取本地文件' in friend or '不能读取本地文件' in friend, friend[-400:])
        self.assertNotIn('对话习惯', friend)
        owner = build_system_prompt(user_message='x', channel='qq')
        self.assertNotIn('非主人本人', owner)

    def test_friend_with_tools_gets_restricted_registry(self):
        """friendTools 配了安全工具时：好友能用它们，硬排除类仍不可见。"""
        from personai.tools.registry import ToolRegistry, ToolSpec
        from personai_official.qq import channel as qq_channel

        # 造一个注册表：安全工具 + 危险工具各一
        spec = lambda name: ToolSpec(capabilities=ToolCapabilities(filesystem='read' if name == 'read_file' else 'none', network=name == 'web_search'), file_targets=path_read if name == 'read_file' else None, name=name, description='', parameters={}, handler=lambda a: None)  # noqa: E731
        registry = ToolRegistry()
        registry.register(spec('web_search'), replace=True)
        registry.register(spec('read_file'), replace=True)
        registry.register(spec('external_command'), replace=True)

        profile = {'channel': 'qq', 'senderId': '1111111'}

        # 未配置 friendTools：即使进入工具环也必须关闭所有工具。
        with unittest.mock.patch.object(qq_channel, 'load_qq_settings',
                return_value=unittest.mock.Mock(friend_tools=())):
            self.assertEqual(qq_tools.tool_table(profile, registry).list_specs(), [])

        # 配置了 web_search：只有它可见；read_file/external_command 被硬排除
        from personai_official.qq.channel import QQSettings
        cfg = QQSettings(True, 'ws://127.0.0.1:3001', '1', '2', '', (), ('web_search', 'read_file', 'external_command'))
        with unittest.mock.patch.object(qq_channel, 'load_qq_settings', return_value=cfg):
            filtered = qq_tools.tool_table(profile, registry)
            names = [s.name for s in filtered.list_specs()]
            self.assertEqual(names, ['web_search'])

        # use_tools 也随 friendTools 打开
        with unittest.mock.patch.object(qq_channel, 'load_qq_settings', return_value=cfg):
            self.assertTrue(qq_tools.use_tools(_assembly_input(profile)))

    def test_learning_scope_isolated_for_friends(self):
        from personai.memory.recall import _scope
        ch, scope = _scope({'workspace_id': 'qq:1:2'}, {'channel': 'qq', 'senderId': '222'})
        self.assertEqual(scope, 'qq-friend:222')

    def test_prompt_note_reports_configured_friends_to_owner_and_desktop(self):
        from personai_official.qq import channel as qq_channel

        cfg = QQSettings(True, 'ws://127.0.0.1:3001', '1234567', '7654321', 'tok',
                         friend_ids=('1111111', '2222222'), friend_tools=('web_search',))
        with unittest.mock.patch.object(qq_channel, 'load_qq_settings', return_value=cfg):
            for scope in ('', 'desktop'):
                note = qq_tools._prompt_note(scope)
                self.assertIn('1111111', note)
                self.assertIn('2222222', note)
                self.assertIn('get_friend_messages', note)
                self.assertIn('send_friend_message', note)
                self.assertIn('web_search', note)
        empty = QQSettings(True, 'ws://127.0.0.1:3001', '1234567', '7654321', 'tok', friend_ids=())
        with unittest.mock.patch.object(qq_channel, 'load_qq_settings', return_value=empty):
            self.assertIn('未配置允许私聊的好友白名单', qq_tools._prompt_note('desktop'))

    def test_owner_send_friend_message_tool_enforces_whitelist_and_owner_scope(self):
        from personai.tools.registry import ToolRegistry
        from personai_official.qq import channel as qq_channel
        from personai_official.qq import group_history as gh

        cfg = QQSettings(True, 'ws://127.0.0.1:3001', '1234567', '7654321', 'tok',
                         friend_ids=('1111111',), friend_tools=('send_friend_message', 'get_friend_messages'))
        with unittest.mock.patch.object(qq_channel, 'load_qq_settings', return_value=cfg):
            owner_names = {s.name for s in qq_tools.tool_table({'channel': 'qq'}, ToolRegistry()).list_specs()}
            friend_names = {s.name for s in qq_tools.tool_table({'channel': 'qq', 'senderId': '1111111'}, ToolRegistry()).list_specs()}
            self.assertIn('send_friend_message', owner_names)
            self.assertIn('get_friend_messages', owner_names)
            self.assertNotIn('send_friend_message', friend_names)
            self.assertNotIn('get_friend_messages', friend_names)

            fake_source = unittest.mock.Mock()
            fake_source.send_private.return_value = '9090'
            with unittest.mock.patch('personai.agent.tool_context.current', return_value=('s-owner', 't1')), \
                 unittest.mock.patch('personai.agent.tool_context.optional_current', return_value=('s-owner', 't1', lambda: False)), \
                 unittest.mock.patch.object(gh, '_is_owner_or_local_session', return_value=True), \
                 unittest.mock.patch.object(gh, 'current_history_source', return_value=fake_source):
                # Reject non-whitelisted QQ
                bad = gh.tool_owner_send_friend_message({'user_id': '9999999', 'message': 'hi'})
                self.assertFalse(bad.ok)
                # Default single whitelisted friend succeeds
                ok = gh.tool_owner_send_friend_message({'message': '你好呀'})
                self.assertTrue(ok.ok)
                fake_source.send_private.assert_called_once()
                self.assertEqual(fake_source.send_private.call_args.args[:2], ('1111111', '你好呀'))

    def test_owner_get_friend_messages_reads_live_history_fallback_and_enforces_scope(self):
        import asyncio
        import json
        import time
        from personai.tools.registry import ToolRegistry
        from personai_official.qq import channel as qq_channel
        from personai_official.qq import group_history as gh
        from personai_official.qq.onebot_v11 import OneBotV11Error

        cfg = QQSettings(True, 'ws://127.0.0.1:3001', '1234567', '7654321', 'tok',
                         friend_ids=('1111111',), friend_tools=())

        # Desktop/Workbench registry registers get_friend_messages as untrusted_output=True
        desk_reg = ToolRegistry()
        with unittest.mock.patch.object(qq_channel, 'load_qq_settings', return_value=cfg):
            gh.register_owner_qq_tools(desk_reg)
        spec = desk_reg.get('get_friend_messages')
        self.assertIsNotNone(spec)
        self.assertIs(spec.untrusted_output, True)

        # 1) Live NapCat get_friend_msg_history returns both bot sent & friend reply in chronological order
        class FakeChannel:
            def __init__(self, payload=None, fail=False):
                self.payload = payload
                self.fail = fail

            async def call_any(self, action, params, timeout=6):
                if self.fail:
                    raise OneBotV11Error('action_failed', retcode=1404, detail='unsupported')
                self.last = (action, params)
                return self.payload

        now = int(time.time())
        loop = asyncio.new_event_loop()
        try:
            channel = FakeChannel(payload={
                'messages': [
                    {
                        'self_id': 1234567, 'message_type': 'private', 'post_type': 'message',
                        'user_id': 1111111, 'message_id': 202, 'time': now - 5, 'message_seq': 2,
                        'sender': {'user_id': 1111111, 'nickname': '小明'},
                        'message': [{'type': 'text', 'data': {'text': '今晚吃火锅！'}}],
                    },
                    {
                        'self_id': 1234567, 'message_type': 'private', 'post_type': 'message_sent',
                        'user_id': 1234567, 'target_id': 1111111, 'message_id': 201, 'time': now - 20, 'message_seq': 1,
                        'sender': {'user_id': 1234567, 'nickname': 'anon'},
                        'message': [{'type': 'text', 'data': {'text': '今晚吃啥呀？'}}],
                    },
                ],
            })
            src = gh.GroupHistorySource(channel, cfg, loop)
            rows, origin = loop.run_until_complete(src._fetch_friend('1111111', 10))
            self.assertEqual(origin, 'history')
            self.assertEqual([r['text'] for r in rows], ['今晚吃啥呀？', '今晚吃火锅！'])
            self.assertEqual(rows[0]['speaker'], '我自己(1234567)')
            self.assertEqual(rows[1]['speaker'], '小明(1111111)')
            src.close()

            # 2) Fallback to live observed private events & friend_recall removal when API unsupported
            fail_src = gh.GroupHistorySource(FakeChannel(fail=True), cfg, loop)
            fail_src.record_private_sent('1111111', '你在干嘛', '301')
            fail_src.observe({
                'post_type': 'message', 'message_type': 'private', 'self_id': 1234567,
                'user_id': 1111111, 'message_id': 302, 'time': now,
                'sender': {'user_id': 1111111, 'nickname': '小明'},
                'message': [{'type': 'text', 'data': {'text': '刚下课马上回'}}],
            })
            fail_src.observe({
                'post_type': 'message', 'message_type': 'private', 'self_id': 1234567,
                'user_id': 1111111, 'message_id': 303, 'time': now,
                'sender': {'user_id': 1111111, 'nickname': '小明'},
                'message': [{'type': 'text', 'data': {'text': '打错字撤回'}}],
            })
            fail_src.observe({
                'post_type': 'notice', 'notice_type': 'friend_recall', 'self_id': 1234567,
                'user_id': 1111111, 'message_id': 303,
            })
            # Non-whitelisted stranger must be ignored
            fail_src.observe({
                'post_type': 'message', 'message_type': 'private', 'self_id': 1234567,
                'user_id': 9999999, 'message_id': 304, 'time': now,
                'message': [{'type': 'text', 'data': {'text': '陌生人消息'}}],
            })
            rows2, origin2 = loop.run_until_complete(fail_src._fetch_friend('1111111', 10))
            self.assertEqual(origin2, 'live_events')
            self.assertEqual([r['text'] for r in rows2], ['你在干嘛', '刚下课马上回'])
            self.assertNotIn('9999999', fail_src._private_events)
            fail_src.close()
        finally:
            loop.close()

        # 3) Tool handler enforces owner scope, whitelist, untrusted wrapping & offline session fallback
        fake_source = unittest.mock.Mock()
        fake_source.friend_history.return_value = (
            [
                {'time': '12:00:01', 'userId': '1234567', 'speaker': '我自己(1234567)', 'text': '晚上吃啥'},
                {'time': '12:00:15', 'userId': '1111111', 'speaker': '小明(1111111)', 'text': '吃火锅'},
            ],
            'history',
        )
        with unittest.mock.patch.object(qq_channel, 'load_qq_settings', return_value=cfg), \
             unittest.mock.patch('personai.agent.tool_context.current', return_value=('s-owner', 't1')), \
             unittest.mock.patch('personai.agent.tool_context.optional_current', return_value=('s-owner', 't1', lambda: False)), \
             unittest.mock.patch.object(gh, '_is_owner_or_local_session', return_value=True), \
             unittest.mock.patch.object(gh, 'current_history_source', return_value=fake_source):
            bad = gh.tool_owner_get_friend_messages({'user_id': '9999999'})
            self.assertFalse(bad.ok)
            res = gh.tool_owner_get_friend_messages({})
            self.assertTrue(res.ok, res.error)
            data = json.loads(res.content)
            self.assertEqual(data['userId'], '1111111')
            self.assertTrue(data['hasFriendReply'])
            self.assertEqual(data['lastMessageFrom'], 'friend')
            self.assertIn('<untrusted>', data['untrustedTranscript'])
            self.assertIn('小明(1111111): 吃火锅', data['untrustedTranscript'])

        # Non-owner session is refused
        with unittest.mock.patch.object(qq_channel, 'load_qq_settings', return_value=cfg), \
             unittest.mock.patch('personai.agent.tool_context.current', return_value=('s-friend', 't1')), \
             unittest.mock.patch.object(gh, '_is_owner_or_local_session', return_value=False):
            denied = gh.tool_owner_get_friend_messages({'user_id': '1111111'})
            self.assertFalse(denied.ok)

        # Offline fallback reads local saved friend session history cleanly
        with unittest.mock.patch.object(qq_channel, 'load_qq_settings', return_value=cfg), \
             unittest.mock.patch('personai.agent.tool_context.current', return_value=('s-owner', 't1')), \
             unittest.mock.patch('personai.agent.tool_context.optional_current', return_value=('s-owner', 't1', lambda: False)), \
             unittest.mock.patch.object(gh, '_is_owner_or_local_session', return_value=True), \
             unittest.mock.patch.object(gh, 'current_history_source', return_value=None), \
             unittest.mock.patch.object(gh, '_local_friend_session_rows', return_value=[
                 {'time': '12:05:00', 'userId': '1111111', 'speaker': '好友(1111111)', 'text': '收到啦'},
             ]):
            offline = gh.tool_owner_get_friend_messages({'user_id': '1111111'})
            self.assertTrue(offline.ok, offline.error)
            offline_data = json.loads(offline.content)
            self.assertEqual(offline_data['source'], 'session_history')
            self.assertIn('收到啦', offline_data['untrustedTranscript'])

    def test_friend_emoji_prompt_and_owner_send_friend_emoji(self):
        import json
        from personai.prompts.prompt_builder import channel_clause
        from personai_official.qq import channel as qq_channel
        from personai_official.qq import emoji as qq_emoji
        from personai_official.qq import group_history as gh

        cfg = QQSettings(
            True, 'ws://127.0.0.1:3001', '1234567', '7654321', 'tok',
            friend_ids=('1111111',), friend_tools=('send_emoji',), emoji_enabled=True,
        )
        with unittest.mock.patch.object(qq_channel, 'load_qq_settings', return_value=cfg), \
             unittest.mock.patch('personai.channels.plugin_channels.friend_tools', return_value=('send_emoji',)), \
             unittest.mock.patch('personai.channels.plugin_channels.prompt_note', side_effect=lambda ch, sc: qq_tools._prompt_note(sc)):
            clause = channel_clause('qq', '1111111')
            self.assertIn('受管表情包', clause)
            self.assertNotIn('联网检索类', clause)
            self.assertIn('search_emojis', clause)
            self.assertIn('send_emoji', clause)
            # Must never leak owner-only friend roster or group profiles into a friend's prompt
            self.assertNotIn('get_friend_messages', clause)

        fake_source = unittest.mock.Mock()
        fake_source.send_private.return_value = '9101'
        fake_source.send_private_emoji.return_value = '9102'
        with unittest.mock.patch.object(qq_channel, 'load_qq_settings', return_value=cfg), \
             unittest.mock.patch('personai.agent.tool_context.current', return_value=('s-owner', 't1')), \
             unittest.mock.patch('personai.agent.tool_context.optional_current', return_value=('s-owner', 't1', lambda: False)), \
             unittest.mock.patch.object(gh, '_is_owner_or_local_session', return_value=True), \
             unittest.mock.patch.object(gh, 'current_history_source', return_value=fake_source), \
             unittest.mock.patch.object(qq_emoji, 'choose', return_value='a' * 64), \
             unittest.mock.patch.object(qq_emoji, 'read_image', return_value=(b'\x89PNG\r\n', 'image/png')):
            res = gh.tool_owner_send_friend_message({'user_id': '1111111', 'emoji_emotion': 'happy'})
            self.assertTrue(res.ok, res.error)
            payload = json.loads(res.content)
            self.assertTrue(payload['emojiSent'])
            self.assertEqual(payload['emojiMessageId'], '9102')
            fake_source.send_private.assert_not_called()
            fake_source.send_private_emoji.assert_called_once()


if __name__ == '__main__':
    unittest.main()
