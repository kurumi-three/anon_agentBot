"""What the installed QQ package provides to the core (decision 0014).

Registered when the plugin service loads the QQ package, whether or not QQ is
enabled or connected: the settings page, the emoji library routes, the
owner's namespace for memory eligibility, and (decision 0017) the admin page
"系统 → 外部连接" with its diagnostics card. ``register_package()`` returns the
functions that remove them.

It lives on the admin side because it carries the QQ admin pages and routes;
step 2 of decision 0014 moves all QQ code into one package directory.
"""
from __future__ import annotations

from dataclasses import asdict

from .channel import QQ_ID_PATTERN

# Settings page fields. Layout: connection and who may use it (owner, friends,
# groups) first, the two tool allowlists (large controls) last.
FIELDS = (
    dict(key='enabled', label='启用 QQ 接入', default=False),
    dict(key='url', label='OneBot v11 WebSocket 地址', default='ws://127.0.0.1:3001',
         hint='兼容 NapCat、LLOneBot 等提供 OneBot v11 正向 WebSocket 的 QQ 接入端。'),
    dict(key='bot_id', label='机器人 QQ 号', default=''),
    dict(key='token', label='Access Token', default='', kind='password', hint='留空保留已存口令。'),
    dict(key='owner_id', label='允许使用的 QQ 号', default='',
         hint='主人账号：完整记忆；可用工具由下面的“QQ 主人权限”决定。'),
    dict(key='owner_access', label='QQ 主人权限', default='read-only',
         choices=[{'id': 'read-only', 'label': '受限（默认）：记忆、表情、联网搜索、系统状态'},
                  {'id': 'full', 'label': '完整：与电脑上的桌宠相同，可在 QQ 里确认操作'}],
         hint='只作用于你的 QQ 私聊，好友和群不变。完整档下：拿到你 QQ 号的人就能操作这台电脑；'
              '命令输出和文件内容会经过 QQ 的服务器；批准的命令无法撤销，也能修改包括本设置在内的任何应用文件。'
              '确认时请长按那条确认消息选“回复”，再回“确认”或“拒绝”。QQ 里没有切换指令，但完整档下批准的命令仍能改写保存本设置的文件；'
              '切回受限会作废待确认项并停止正在运行的操作。'),
    dict(key='friend_ids', label='好友白名单（每行一个 QQ 号）', default=[], kind='lines',
         linePattern=QQ_ID_PATTERN, lineHint='请填写 5～20 位数字，首位不能为 0。',
         hint='好友可以私聊机器人：会话和记忆独立，不共享你的内容。'),
    dict(key='group_ids', label='允许接入的群号（每行一个）', default=[], kind='lines',
         linePattern=QQ_ID_PATTERN, lineHint='请填写 5～20 位数字，首位不能为 0。',
         hint='每行填写一个群号，可从 QQ 群资料复制。'),
    dict(key='group_at_only', label='群内仅响应 @机器人', default=True,
         hint='在 QQ 输入 @ 后从成员列表点选机器人；手打 @昵称 不会触发。关闭后群内任何普通消息都会进入机器人。'),
    dict(key='group_cooldown_seconds', label='群消息冷却时间（秒）', default=3, minimum=0, maximum=30,
         hint='同群两轮回复之间的最短间隔。间隔内收到的消息可合并或排队。'),
    dict(key='group_chime_enabled', label='群聊潜水旁听与感兴趣插话', default=False,
         hint='开启后（需保持“群内仅响应 @机器人”开启）：平时静默缓存群聊上下文不消耗 Token；每攒够几条消息或提到桌宠名字/关注词时，自动使用决策模型判断是否契合 SOUL.md 兴趣并自然接话，同时也会自然欢迎入群新群友。'),
    dict(key='group_chime_every_messages', label='每攒几条群消息评估一次', default=8, minimum=3, maximum=30,
         hint='白名单群每累计这么多条未 @ 消息就做一次兴趣判断；直接提到桌宠名字或关注词时会立即评估。'),
    dict(key='group_chime_cooldown_minutes', label='主动插话冷却间隔（分钟）', default=5, minimum=1, maximum=120,
         hint='同一群两次主动插话之间的最短间隔，防止刷屏打扰群友；被直接 @ 时不受此限制。'),
    dict(key='group_chime_keywords', label='额外关注的话题词（每行一个，可选）', default=[], kind='lines',
         hint='群聊出现这些词时优先触发兴趣判断；留空则完全按桌宠名字与 SOUL.md 人设兴趣自动判断。'),
    dict(key='emoji_enabled', label='允许发送与收录表情包', default=False,
         hint='开启后支持在聊天中发送表情包（每轮最多一张，冷却 30 秒），并会自动去重收录群友/好友发的动画表情与梗图入库。'),
    dict(key='friend_tools', label='好友可用的工具', default=[], kind='tool-choices',
         hint='勾选好友能用的安全工具（如联网检索）。灰色不可选的涉及本地文件、命令或屏幕，'
              '无论是否勾选都不会对好友开放。不勾则好友只能纯聊天。'),
    dict(key='group_tools', label='群内可用工具', default=['web_search', 'recall_memory', 'get_group_members'],
         kind='tool-choices',
         hint='可选联网搜索、本群历史、成员查询和受控表情发送；本机操作、保存记忆及需要确认的工具始终禁用。'),
)
APPLY_HINT = '保存后重新建立 QQ 连接。'
# The QQ connection's own status and error codes, for its page and status card
# (decision 0017: the core frontend no longer words QQ's errors).
STATUS_TEXT = {
    'unreachable': '连不上 QQ 接入端：请确认 NapCat 或 LLOneBot 已启动，且地址和端口与接入端一致。会自动重试。',
    'connection_lost': '与 QQ 接入端的连接中断，正在自动重连。',
    'heartbeat_timeout': 'WebSocket 心跳超时，正在自动重连。请查看 NapCat/LLOneBot 运行日志与服务器负载。',
    'message_too_large': 'QQ 接入端返回的数据超过单帧大小上限，正在重连。',
    'api_timeout': 'QQ 接入端接口响应超时，正在重新连接。',
    'qq_offline': 'QQ 账号离线或正在重新登录，请在 NapCat/LLOneBot 查看登录状态；重新登录后会自动恢复连接。',
    'adapter_unhealthy': 'QQ 接入端报告运行异常，请查看 NapCat/LLOneBot 日志。',
    'authentication': 'Access Token 与接入端不一致，连接被拒绝。',
    'redirect_refused': '接入端返回了重定向，为保护口令已拒绝连接。',
    'bot_mismatch': '接入端登录的账号与“机器人 QQ 号”不一致。',
    'configuration_or_storage': 'QQ 配置无效，或渠道数据库无法打开。',
    'reply_backlog': '待发送的回复积压过多，暂停接收新消息。',
    'storage_error': '渠道数据库读写失败，请查看日志。',
    'delivery_unconfirmed': '有消息发出后没有收到回执，未自动重发。',
    'napcat_network_zombie': 'NapCat 底层 QQ 连接假死（1006514 网络连接异常），请重启服务器上的 napcat 与 personai 容器恢复。',
    'stop_timeout': '旧连接仍在退出，暂不启动新连接。',
    'plugin_lifecycle': 'QQ 插件启停异常，请查看日志。',
}
GROUP_TOOL_CHOICES = (
    {'id': 'web_search', 'label': '联网搜索'},
    {'id': 'recall_memory', 'label': '回忆当前群聊历史'},
    {'id': 'get_group_members', 'label': '查询本群成员（昵称、群名片、群角色）'},
    {'id': 'get_group_messages', 'label': '主动翻阅本群近期聊天记录'},
    {'id': 'send_emoji', 'label': '发送表情（需开启表情发送）'},
)


def _load(status):
    from .channel import load_qq_settings
    raw = asdict(load_qq_settings(with_token=False))
    raw['token'] = ''
    extra = {'status': status()}
    # Friend tools: every registered tool; local capabilities are shown but not selectable.
    try:
        from personai.tools.capabilities import remote_safe
        from personai.tools.registry import get_default_registry
        choices = sorted(
            ({'id': spec.name, 'label': spec.name, 'disabled': True} if not remote_safe(spec)
             else {'id': spec.name, 'label': spec.name}
             for spec in get_default_registry().list_specs()),
            key=lambda c: (c.get('disabled', False), c['id']))
    except Exception:  # noqa: BLE001 - the page still loads without tool choices
        choices = []
    _qq_internal = {
        'send_emoji', 'search_emojis', 'save_emoji',
        'get_group_messages', 'send_group_message',
        'get_friend_messages', 'send_friend_message',
        'poke_user', 'recall_message',
        'update_member_impression', 'learn_group_slang', 'get_group_social_profile',
    }
    choices = [choice for choice in choices if choice['id'] not in _qq_internal]
    choices.append({'id': 'send_emoji', 'label': '发送表情（需开启表情发送）'})
    extra['toolChoices'] = choices
    # Keep selectable preferences stable when global web access is disabled.
    extra['groupToolChoices'] = [dict(choice) for choice in GROUP_TOOL_CHOICES]
    return raw, extra


def _save(values):
    from .channel import QQSettings, save_qq_settings
    save_qq_settings(QQSettings(values['enabled'], values['url'], values['bot_id'], values['owner_id'],
                                friend_ids=tuple(values.get('friend_ids') or ()),
                                friend_tools=tuple(values.get('friend_tools') or ()),
                                group_ids=tuple(values.get('group_ids') or ()),
                                group_tools=tuple(values.get('group_tools') or ()),
                                group_at_only=values['group_at_only'],
                                group_cooldown_seconds=values['group_cooldown_seconds'],
                                emoji_enabled=values['emoji_enabled'],
                                owner_access=values['owner_access'],
                                group_chime_enabled=values['group_chime_enabled'],
                                group_chime_every_messages=values['group_chime_every_messages'],
                                group_chime_cooldown_minutes=values['group_chime_cooldown_minutes'],
                                group_chime_keywords=tuple(values.get('group_chime_keywords') or ())),
                     new_token=values['token'])


def _revision_extra():
    # The encrypted credential marker, never its value.
    from personai.config import get_personai_dir, load_json_guarded
    return load_json_guarded(get_personai_dir() / 'qq-channel.json', {})


def _tool_choices(extra, key):
    return extra.get('groupToolChoices' if key == 'group_tools' else 'toolChoices', [])


def _owner_namespace():
    from .channel import load_qq_settings
    qq = load_qq_settings(with_token=False)
    return f'qq:{qq.bot_id}:{qq.owner_id}' if qq.bot_id and qq.owner_id and qq.bot_id != qq.owner_id else ''


def _register_emoji_routes(router, success, operation):
    from .admin_emoji import register
    register(router, success, operation)


def _health(status):
    state, error = status.get('state'), status.get('error')
    if state == 'disabled':
        return {'state': 'inactive'}
    if error == 'status_unavailable':
        return {'state': 'unknown'}
    if error:
        immediate = error in {'qq_offline', 'authentication', 'bot_mismatch',
                              'configuration_or_storage', 'missing_dependency', 'redirect_refused'}
        message = STATUS_TEXT.get(error, 'QQ 连接异常，请检查连接设置和运行日志。')
        if error == 'qq_offline':
            message = 'QQ 账号已离线，请在接入端检查登录状态，登录恢复后会自动重连。'
        return {'state': 'failed', 'incidentKey': 'qq.connection',
                'severity': 'error' if immediate else 'warning', 'message': message, 'immediate': immediate}
    if state == 'connected':
        return {'state': 'healthy'}
    return {'state': 'unknown'}


def register_package(*, status, restart):
    """Register the installed QQ package's hooks. ``status()`` reports the QQ
    connection for the settings page; ``restart()`` re-reads the enabled
    setting after a save. Returns the removal functions; on failure nothing
    stays registered and the error is raised."""
    from .emoji import MAX_IMPORT_BYTES
    from personai.plugins import package_hooks as hooks
    section = hooks.SettingsSection(
        name='qq', fields=FIELDS, apply_hint=APPLY_HINT, load=lambda: _load(status), save=_save,
        absent_defaults={'token': ''}, revision_extra=_revision_extra, tool_choices=_tool_choices,
        after_save=restart)
    routes = hooks.AdminRoutes(owner='builtin.qq', register=_register_emoji_routes,
                               upload_limits={'/api/v1/admin/qq/emojis/import': (MAX_IMPORT_BYTES, False)})
    page = hooks.AdminPage(id='qq', owner='builtin.qq', group='system', label='外部连接',
                           title='外部连接 · QQ', description='配置 QQ 私聊、群白名单和群内工具，连接同一个桌宠。',
                           settings='qq', panels=('qq-emoji',), status_text=STATUS_TEXT, status=status, health=_health)
    return hooks.register_all(lambda: hooks.register_section(section),
                              lambda: hooks.register_routes(routes),
                              lambda: hooks.register_owner_namespace('qq', _owner_namespace),
                              lambda: hooks.register_page(page))
