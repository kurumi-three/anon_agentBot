# -*- coding: utf-8 -*-
"""渠道语境块：QQ 轮次知道自己在 QQ，桌面轮次零变化。"""
from __future__ import annotations

import unittest

from personai.prompts.prompt_builder import build_system_prompt, channel_clause
from personai.agent.conversation import build_conversation_prompt


class ChannelClauseTests(unittest.TestCase):
    def test_qq_clause_covers_platform_facts_and_style(self):
        clause = channel_clause("qq")
        # 平台事实：消息来源与送达方式
        self.assertIn("手机 QQ", clause)
        # 表达约束：口语化、避免手机上难读的格式
        self.assertIn("口语化", clause)
        self.assertIn("Markdown", clause)
        # 远程边界：工具授权要回电脑确认
        self.assertIn("工具授权", clause)
        # 人设护栏：风格不能覆盖诚实
        self.assertIn("诚实", clause)

    def test_desktop_and_unknown_channels_get_no_clause(self):
        # 桌面是默认渠道，注入任何块都是回归
        self.assertEqual(channel_clause(""), "")
        self.assertEqual(channel_clause("desktop"), "")
        # 未知渠道宁缺勿错：没有平台事实就不要编
        self.assertEqual(channel_clause("telegram"), "")
        self.assertEqual(channel_clause("  QQ  "), channel_clause("qq"))

    def test_build_system_prompt_injects_clause_after_role_before_time(self):
        qq = build_system_prompt(user_message="在吗", channel="qq")
        self.assertIn("## 当前渠道：QQ 私聊", qq)
        # 渠道块紧跟角色（改写"本轮怎么说话"），在时间/记忆之前
        self.assertLess(qq.index("当前渠道"), qq.index("[当前时间]"))

    def test_desktop_prompt_is_byte_identical_without_channel(self):
        # 不传 channel（既有全部调用点）输出必须与旧实现逐字一致
        self.assertEqual(
            build_system_prompt(user_message="你好"),
            build_system_prompt(user_message="你好", channel=""),
        )
        self.assertNotIn("当前渠道", build_system_prompt(user_message="你好"))

    def test_conversation_profile_flows_into_prompt(self):
        # chat_api -> build_conversation_prompt 的透传链：
        # harness_spec.conversation.channel -> build_system_prompt(channel=...)
        qq = build_conversation_prompt("在吗", {"channel": "qq", "emotionEnabled": False})
        desktop = build_conversation_prompt("在吗", {"channel": "desktop", "emotionEnabled": False})
        legacy = build_conversation_prompt("在吗", {})
        self.assertIn("当前渠道：QQ 私聊", qq)
        self.assertNotIn("当前渠道", desktop)
        # 旧会话档案缺 channel 时按无渠道处理，不炸不注入
        self.assertNotIn("当前渠道", legacy)


if __name__ == "__main__":
    unittest.main()