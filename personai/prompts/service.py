"""Shared prompt construction. No model calls, Qt dependencies or memory writes."""
from dataclasses import dataclass
import hashlib


@dataclass(frozen=True)
class PromptParts:
    stable: str
    dynamic: str

    @property
    def fingerprint(self):
        return hashlib.sha256(self.stable.encode('utf8')).hexdigest()


class PromptService:
    def build(self, user_message, profile=None):
        if profile:
            return PromptParts(build_conversation_prompt(user_message, profile),
                               build_conversation_context(user_message, profile))
        from personai.prompts.prompt_builder import build_prompt_parts
        from personai.prompts.assistant_identity import task_clause
        stable, dynamic = build_prompt_parts(user_message=user_message)
        return PromptParts(stable + '\n\n' + task_clause(), dynamic)


def build_conversation_prompt(user_message: str, profile: dict) -> str:
    """**system 提示词（稳定段）**。

    只含每轮字节不变的段：角色、渠道语境、对话习惯、不可信内容声明。
    这才是应该放 system 的东西——提供方按字节前缀缓存，这段不变，长会话
    就只有尾巴付全价。

    动态段（时间/记忆/感知上下文/knowledge/pack）走
    ``build_conversation_context`` 落消息尾巴，不能放这里：
    实测同一会话的缓存命中率在 2% 和 98% 之间横跳，就是这么来的。

    渠道语境从会话档案透传：QQ 轮次知道自己在手机私聊里，桌面轮次零变化。
    senderId 非空表示受限远程身份；工具按独立白名单过滤，不注入主人记忆。
    """
    from personai.prompts import prompt_builder
    channel = str((profile or {}).get("channel") or "")
    sender = str((profile or {}).get("senderId") or "")
    if channel == 'qq' and profile.get('groupId'):
        sender = 'group:' + str(profile['groupId'])
    return prompt_builder._static_sections(None, channel, sender)


def build_conversation_context(user_message: str, profile: dict) -> str:
    """**本轮动态上下文**。调用方把它作为末尾的 user 消息追加，**不要拼进 system**。

    追加在历史末尾而不是 system 开头，是为了保住前缀缓存：
        轮1: [S, u1, dyn1]
        轮2: [S, u1, a1, u2, dyn2]   ← 与轮1 共享前缀 [S, u1]
        轮3: [S, u1, a1, u2, a2, u3, dyn3]
    如果放 system 开头，每轮一个字节的变化就会把整个历史的前缀缓存作废。
    """
    from personai.prompts import prompt_builder
    channel = str((profile or {}).get("channel") or "")
    sender = str((profile or {}).get("senderId") or "")
    if channel == 'qq' and profile.get('groupId'):
        sender = 'group:' + str(profile['groupId'])
    return prompt_builder._dynamic_sections(user_message, channel, sender)
