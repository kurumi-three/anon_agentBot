# -*- coding: utf-8 -*-
"""QQ 好友白名单：权限分级、记忆隔离、会话隔离。"""
from __future__ import annotations
from personai.tools.capabilities import ToolCapabilities, path_read, study_read, study_import, document_write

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


if __name__ == '__main__':
    unittest.main()
