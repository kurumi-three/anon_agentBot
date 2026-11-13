"""Validated, headless settings shared by the browser and desktop runtime."""
from __future__ import annotations

import math
from dataclasses import asdict

from personai.admin import store as admin_store
from personai.common import event_bus, settings_store
from personai.config import atomic_write_json, get_personai_dir, load_app_config


def field(key, label, default, *, kind=None, choices=None, minimum=None, maximum=None, hint='', advanced=False):
    return dict(key=key, label=label, default=default,
                kind=kind or ('boolean' if type(default) is bool else 'number' if type(default) in (float, int) else 'text'),
                choices=choices, minimum=minimum, maximum=maximum, hint=hint, advanced=advanced)


FIELDS = {
    'decision': [
        field('decision.enabled', '允许显式调用本地模型', False, hint='保留已安装模型与调用接口，供后续扩展使用；当前聊天和任务不会自动调用。'),
    ],
    'permissions': [
        field('tools.webAccess.enabled', '联网搜索与网页读取', False),
        field('plugins.gal.enabled', 'Gal 陪玩插件', True,
              hint='识别游戏窗口文字与状态的工具；关闭后这些工具和下面的界面自动化都不再提供。'),
        field('tools.uiAutomation.enabled', '界面自动化', False, hint='允许对白名单窗口点击和按键；白名单为空时拒绝所有操作。需要 Gal 陪玩插件开启。'),
        field('tools.uiAutomation.allowedProcesses', '允许操作的进程（每行一个进程名）', [], kind='lines',
              hint='例如 notes.exe。留空会拒绝所有自动化操作，也不能通过对话开启；支持名称前缀加 *，请填写需要操作的应用。'),
        field('tools.selfConfig.enabled', '允许桌宠申请调整权限', False),
        field('tools.learnSkill.enabled', '自学技能', False),
    ],
    'behavior': [
        field('deskNotes.enabled', '书桌笺巡检', True),
        field('notifications.enabled', '系统通知', True),
    ],
    'privacy': [
        field('privacy.fullscreenDoNotDisturb', '全屏免打扰', False,
              hint='Windows：前台应用全屏时隐藏主桌宠、暂停后台屏幕感知；退出全屏后恢复。手动隐藏桌宠的选择会保留。'),
        field('privacy.excludedProcesses', '截图排除应用（每行一个进程名）', [], kind='lines',
              hint='例如 notes.exe。前台为列表中的应用时暂停后台截图，窗口截图工具也拒绝这些目标。忽略大小写和 .exe 后缀，不支持通配符；不会对其他截图中的可见窗口逐个遮罩。'),
    ],
    'execution': [
        field('scheduler.enabled', '定时任务', True),
        field('autoReview.enabled', '自动验收', False, hint='委托完成后额外调用评审模型。'),
        field('autoReview.readArtifacts', '验收时读取交付文件', False, hint='文件正文节选会发送给评审模型。'),
        field('agentSessionRetentionDays', '终态会话保留天数', 60, minimum=0, maximum=3650, hint='0 表示不自动清理。'),
        field('tools.allowFullAccess', '允许会话选择完全文件访问', False, hint='默认关闭。开启后，新建会话可选择 danger-full-access，放宽普通文件的工作区边界，仍过滤凭据；同时永久关闭该会话联网工具。这是应用层策略，不是 OS 沙箱。'),
        field('tools.workspaceRoot', '工具工作区根目录', '', hint='新会话的默认目录，用于相对路径和工作区写入。留空时使用应用安装目录；已有会话保持原目录。普通文件读取限于所选工作区。访问其他项目请新建会话选择目录；写入由会话权限控制。'),
        field('tools.readScope', '旧版工具读取范围', 'workspace',
              choices=[{'id': 'workspace', 'label': '仅工作区内（默认）'},
                       {'id': 'anywhere', 'label': '允许读取任意本地路径（类似编码助手，仍拒绝密钥文件）'}],
              hint='仅用于不绑定会话的旧版工具调用。受管会话使用自己的工作区策略，不受此开关扩权；旧版整机读取与联网工具不能同时使用。凭据规则始终生效。'),
        field('tools.extraWorkspaceRoots', '旧版工具额外可读目录（每行一个绝对路径）', [], kind='lines',
              hint='仅用于不绑定会话的旧版工具调用；当前会话不会继承此列表，也不会通过聊天修改它。每行填一个已有项目目录，凭据和系统目录仍被拒绝。受管会话读取其他项目请新建会话选择目录。'),
        field('tools.maxRounds', '单轮最多工具步数', 8, minimum=1, maximum=12,
              hint='一次提问里模型最多能连续调用几轮工具。调太小会“读完就断”（轮数用尽，还没汇总）；调太大则会多花请求。默认 8。'),
        field('tools.codexRunner.enabled', '启用外部 Codex Runner', False,
              hint='可选能力：把单助手任务交给本机 Codex CLI，在固定会话工作区内读取、修改和测试目标项目。Runner 不参与 PersonAI 自身代码开发。'),
        field('tools.codexRunner.executable', 'Codex CLI 可执行文件', 'codex',
              hint='默认从 PATH 查找；也可填写 codex.exe 的绝对路径。'),
        field('tools.codexRunner.timeoutSeconds', '外部 Runner 超时（秒）', 1800, minimum=30, maximum=3600),
    ],
    'memory': [
        field('autoMemoryEnabled', '自动提取长期记忆', True),
        field('conversationHabitsEnabled', '学习对话习惯', True),
    ],
    'vision': [
        field('visionProviderId', '带图聊天的备用视觉模型', '', kind='provider', hint='主模型勾选“支持图片”时直接用主模型；未勾选时才使用这里的模型。留空沿用屏幕感知或已有视觉模型选择规则。'),
        field('enabled', '后台屏幕感知', False, hint='定时截图；发生变化时发送给所选视觉模型分析，保存文字摘要。'),
        field('ocr_fallback_enabled', '本地 OCR 回退', False),
        field('interval_seconds', '截图间隔（秒）', 30, minimum=5, maximum=3600),
        field('min_change_threshold', '画面变化阈值', 0.05, minimum=0, maximum=1),
        field('vision_provider_id', '屏幕感知模型', '', kind='provider'),
    ],
    'speech': [
        field('speechInputEnabled', '语音输入', True),
        field('speechAlwaysListeningEnabled', '持续监听麦克风', False),
        field('speechWakeWordRequired', '必须说唤醒词', False),
        field('speechWakeWords', '唤醒词（每行一个）', ['小喵', '悠小喵'], kind='lines'),
        field('speechBackend', '识别后端', 'sherpa-onnx', choices=['sherpa-onnx', 'openai-api']),
        field('speechProviderId', '语音识别 Provider', '', kind='provider'),
        field('speechModel', '语音识别模型', 'whisper-1'),
        field('speechLanguage', '识别语言', 'zh'),
        field('speechSilenceSeconds', '静音结束时间（秒）', 1.6, minimum=0.4, maximum=5),
        field('speechMergeWindowSeconds', '连续语句合并窗口（秒）', 0.9, minimum=0, maximum=5),
        field('speechSilenceThreshold', '静音阈值', 0.018, minimum=0.001, maximum=0.2),
        field('speechKwsThreshold', '唤醒词阈值', 0.55, minimum=0.1, maximum=0.8),
        field('speechAdaptiveVad', '自适应语音检测', True),
        field('speechBargeInEnabled', '说话打断朗读', True),
        field('speechFollowupSeconds', '免唤醒续聊窗口（秒）', 8, minimum=0, maximum=300),
        field('voiceEnabled', '语音朗读', True),
        field('ttsEngine', '朗读引擎', 'edge', choices=['edge', 'gpt-sovits']),
        field('voiceName', 'Edge 音色', 'zh-CN-XiaoyiNeural'),
        field('voiceRate', 'Edge 语速', '+8%'),
        field('ttsGptSovitsBaseUrl', 'GPT-SoVITS 地址', 'http://127.0.0.1:9880'),
        field('ttsGptSovitsReferenceAudio', '参考音频的本机路径', ''),
        field('ttsGptSovitsReferenceText', '参考音频文字', '', kind='multiline'),
        field('ttsGptSovitsSpeed', 'GPT-SoVITS 语速', 1.0, minimum=0.5, maximum=2),
        field('ttsGptSovitsTextLanguage', '合成语言', 'zh'),
        field('ttsGptSovitsPromptLanguage', '参考音频语言', 'zh'),
        field('ttsGptSovitsTimeoutSeconds', '合成超时（秒）', 60, minimum=5, maximum=300),
    ],
    'appearance': [
        field('uiTheme.presetId', '主题配色', 'rose'),
        field('uiTheme.mode', '明暗模式', 'Auto', choices=['Auto', 'Light', 'Dark']),
        field('companionLive2D', 'Live2D model3.json 本机路径', '',
              hint='通常用下方“桌宠形象”导入和切换即可；这里可直接指定库外的模型。留空恢复默认形象；修改后重启桌宠。',
              advanced=True),
        field('companionFps', '立绘帧率', 'smooth',
              choices=[{'id': 'ultra', 'label': '极致（全程 60 fps）'},
                       {'id': 'smooth', 'label': '流畅（空闲 30 / 动作 60 fps，默认）'},
                       {'id': 'standard', 'label': '标准（30 / 30 fps）'},
                       {'id': 'saver', 'label': '省电（15 / 30 fps）'}],
              hint='帧间隔不稳比帧率低更显卡顿；渲染跟不上时自动降一档。重启桌宠生效。'),
    ],
    'recall': [
        field('enabled', '召回过往对话', True, hint='关闭后不向聊天注入历史片段；仍可管理和试搜。'),
        field('recordEnabled', '保存过往对话', True, hint='关闭后停止新增对话片段；已有记忆保留。'),
        field('summaryEnabled', '长对话自动摘要', True, hint='压缩短期窗口外的历史，保留目标、决定、更正和待办；调用模型会产生用量。', advanced=True),
        field('summaryProviderId', '摘要模型', '', kind='provider', hint='留空使用当前聊天模型，也可单独选择适合压缩的模型。', advanced=True),
        field('summaryMinTurns', '摘要触发轮数', 6, minimum=2, maximum=16, advanced=True),
        field('summaryInputChars', '摘要原文预算（字符）', 12000, minimum=2000, maximum=32000, hint='历史达到此长度时也会触发；单次按此预算取完整轮次，特别长的单轮保留首尾并标记省略。', advanced=True),
        field('summaryMaxChars', '摘要长度上限（字符）', 2400, minimum=400, maximum=2400, advanced=True),
        field('embeddingEnabled', '向量语义检索', False, hint='开启后会把对话文本发送至所选向量服务。关闭时使用本地关键词检索。'),
        field('providerId', '向量服务 Provider', '', kind='provider'),
        field('model', 'Embedding 模型名', ''),
        field('vectorBackend', '向量检索方式', 'auto', choices=[{'id': 'auto', 'label': '自动（优先 FAISS/HNSW）'}, {'id': 'exact', 'label': '精确扫描'}], hint='自动模式使用本地索引加速；未安装或索引不可用时回退完整扫描。', advanced=True),
        field('similarityThreshold', '语义相似度门槛', .55, minimum=0, maximum=1, hint='越高越严格。关键词检索继续参与合并，建议用召回试搜检查效果。', advanced=True),
    ],
    'conversation-memory': [
        field('summaryEnabled', '自动压缩当前会话', True, hint='只整理本会话较早内容，完整对话仍保留；会调用模型并计入用量。'),
        field('summaryProviderId', '摘要模型', '', kind='provider', hint='留空使用当前聊天模型。'),
        field('summaryMinTurns', '摘要触发轮数', 6, minimum=2, maximum=16),
        field('summaryInputChars', '摘要原文预算（字符）', 12000, minimum=2000, maximum=32000),
        field('summaryMaxChars', '摘要长度上限（字符）', 2400, minimum=400, maximum=2400),
    ],
    'qq': [
        # 排版约定：连接与「谁能用」（主人/好友/群）放前面，两个工具
        # 白名单是大控件放最后，避免把白名单隔开。
        field('enabled', '启用 QQ 接入', False),
        field('url', 'OneBot v11 WebSocket 地址', 'ws://127.0.0.1:3001',
              hint='兼容 NapCat、LLOneBot 等提供 OneBot v11 正向 WebSocket 的 QQ 接入端。'),
        field('bot_id', '机器人 QQ 号', ''),
        field('token', 'Access Token', '', kind='password', hint='留空保留已存口令。'),
        field('owner_id', '允许使用的 QQ 号', '',
              hint='主人账号：完整记忆；可用工具由下面的“QQ 主人权限”决定。'),
        field('owner_access', 'QQ 主人权限', 'read-only',
              choices=[{'id': 'read-only', 'label': '受限（默认）：记忆、表情、联网搜索、系统状态'},
                       {'id': 'full', 'label': '完整：与电脑上的桌宠相同，可在 QQ 里确认操作'}],
              hint='只作用于你的 QQ 私聊，好友和群不变。完整档下：拿到你 QQ 号的人就能操作这台电脑；'
                   '命令输出和文件内容会经过 QQ 的服务器；批准的命令无法撤销，也能修改包括本设置在内的任何应用文件。'
                   '确认时请长按那条确认消息选“回复”，再回“确认”或“拒绝”。QQ 里没有切换指令，但完整档下批准的命令仍能改写保存本设置的文件；'
                   '切回受限会作废待确认项并停止正在运行的操作。'),
        field('friend_ids', '好友白名单（每行一个 QQ 号）', [], kind='lines',
              hint='好友可以私聊机器人：会话和记忆独立，不共享你的内容。'),
        field('group_ids', '允许接入的群号（每行一个）', [], kind='lines',
              hint='只有列表中的群可以调用机器人；请先在小范围测试群验证。'),
        field('group_at_only', '群内仅响应 @机器人', True,
              hint='在 QQ 输入 @ 后从成员列表点选机器人；手打 @昵称 不会触发。关闭后群内任何普通消息都会进入机器人。'),
        field('group_cooldown_seconds', '群消息冷却时间（秒）', 3, minimum=0, maximum=30,
              hint='同一群内短时间重复 @ 会被静默忽略。'),
        field('emoji_enabled', '允许发送表情包', False,
              hint='这是表情发送总开关，开启后需保存。仅勾选群/好友工具或同步收藏不会自动开启。每轮最多一张，同会话冷却 30 秒。'),
        field('friend_tools', '好友可用的工具', [], kind='tool-choices',
              hint='勾选好友能用的安全工具（如联网检索）。灰色不可选的涉及本地文件、命令或屏幕，'
                   '无论是否勾选都不会对好友开放。不勾则好友只能纯聊天。'),
        field('group_tools', '群内可用工具', ['web_search', 'recall_memory', 'get_group_members'], kind='tool-choices',
              hint='可选联网搜索、本群历史、成员查询和受控表情发送；本机操作、保存记忆及需要确认的工具始终禁用。'),
    ],
}

APPLY_HINTS = {
    'decision': '开关仅影响显式接口调用；程序启动、聊天和任务均不预热或自动调用本地模型。',
    'permissions': '后续工具调用使用新权限；已经执行的操作不会撤销。',
    'behavior': '通知和巡检在下次触发时读取新配置。',
    'privacy': '保存后约 2 秒内应用免打扰状态，截图前也会重新检查。可从托盘关闭后台屏幕感知或手动显示、隐藏桌宠；已发出的模型请求无法撤回。',
    'execution': '定时任务和验收在下次触发时读取；会话保留天数在下次启动清理时生效；工具工作区根目录与外部 Runner 设置在新任务启动时生效。',
    'memory': '后续记忆提取和习惯学习使用新配置。',
    'vision': '桌宠运行时会重启屏幕感知；带图聊天在下次调用时使用新模型。',
    'speech': '朗读在下次播放时使用新配置；语音输入和持续监听设置请重启桌宠后使用。试听使用已保存配置。',
    'appearance': '桌面主题会更新；更换 Live2D 形象需重启桌宠。',
    'recall': '后续召回使用新配置；切换向量模型后需重新建立索引。',
    'conversation-memory': '后续会话使用新的压缩策略；原始对话记录不会被删除。',
    'qq': '保存后重新建立 QQ 连接。',
}


def _get(raw, key, default):
    for part in key.split('.'):
        raw = raw.get(part) if isinstance(raw, dict) else None
    return default if raw is None else raw


def _set(raw, key, value):
    parts = key.split('.')
    for part in parts[:-1]:
        if not isinstance(raw.get(part), dict):
            raw[part] = {}
        raw = raw[part]
    raw[parts[-1]] = value


def snapshot(section):
    if section not in FIELDS:
        raise ValueError('未知配置页')
    fields = [dict(f) for f in FIELDS[section]]
    raw = load_app_config()
    extra = {}
    if section == 'vision':
        raw = {**settings_store.load_vision_settings(),
               'visionProviderId': raw.get('visionProviderId', '')}
    elif section == 'speech':
        from personai.speech.model_download import local_model_status
        extra['localModels'] = local_model_status()
    elif section in {'recall', 'conversation-memory'}:
        from personai.memory import embeddings as memory_embeddings
        raw = memory_embeddings.load_settings()
        if section == 'recall':
            extra['status'] = memory_embeddings.status_text()
            extra['memory'] = memory_embeddings.diagnostics()
    elif section == 'qq':
        try:
            from personai.channels.qq_channel import load_qq_settings
        except ImportError:
            raise ValueError('QQ 连接插件未安装') from None
        from personai.services.plugin_host_service import get_application_plugins
        raw = asdict(load_qq_settings(with_token=False))
        raw['token'] = ''
        extra['status'] = get_application_plugins().qq_status()
        # 好友工具勾选列表：枚举当前注册的全部工具；本地能力标记不可选
        try:
            from personai.tools.registry import get_default_registry
            from personai.tools.capabilities import remote_safe
            extra['toolChoices'] = sorted(
                ({'id': spec.name, 'label': spec.name, 'disabled': True} if not remote_safe(spec)
                 else {'id': spec.name, 'label': spec.name}
                 for spec in get_default_registry().list_specs()),
                key=lambda c: (c.get('disabled', False), c['id']))
        except Exception:
            extra['toolChoices'] = []
        extra['toolChoices'] = [choice for choice in extra['toolChoices'] if choice['id'] != 'send_emoji']
        extra['toolChoices'].append({'id': 'send_emoji', 'label': '发送表情（需开启表情发送）'})
        # Keep selectable preferences stable when global web access is disabled.
        extra['groupToolChoices'] = [
            {'id': 'web_search', 'label': '联网搜索（需同时开启联网工具）'},
            {'id': 'recall_memory', 'label': '回忆当前群聊历史'},
            {'id': 'get_group_members', 'label': '查询本群成员（昵称、群名片、群角色）'},
            {'id': 'send_emoji', 'label': '发送表情（需开启表情发送）'},
        ]
    elif section == 'appearance':
        from personai.desktop import theme_presets
        raw['uiTheme'] = theme_presets.load_ui_theme()
        fields[0]['choices'] = [p['id'] for p in theme_presets.preset_options()]
        fields[0]['default'] = theme_presets.DEFAULT_PRESET_ID
    values = {f['key']: _get(raw, f['key'], f['default']) for f in fields}
    providers = settings_store.load_provider_settings().providers
    for f in fields:
        if f['kind'] == 'provider':
            f['choices'] = [{'id': '', 'label': '跟随默认 / 未配置'}] + [
                {'id': p['id'], 'label': p.get('name') or p['id']} for p in providers if p.get('enabled', True)]
        elif f['kind'] == 'tool-choices':
            # extra 里已枚举好（qq 段）；其它段用不到这种控件，防御性留空
            f['choices'] = extra.get('groupToolChoices' if f['key'] == 'group_tools' else 'toolChoices', [])
    # Include the encrypted QQ credential marker, never its value in a response.
    version = values
    if section == 'qq':
        from personai.config import load_json_guarded
        version = [values, load_json_guarded(get_personai_dir() / 'qq-channel.json', {})]
    return {'section': section, 'revision': admin_store.revision(version), 'fields': fields, 'values': values,
            'applyHint': APPLY_HINTS[section], **extra}


def _validate(fields, values):
    if set(values) != {f['key'] for f in fields}:
        raise ValueError('配置字段不完整或包含未知字段')
    for f in fields:
        v, kind = values[f['key']], f['kind']
        if kind == 'boolean':
            valid = type(v) is bool
        elif kind == 'number':
            valid = type(v) in (float, int) and math.isfinite(v)
            valid = valid and (f['minimum'] is None or v >= f['minimum']) and (f['maximum'] is None or v <= f['maximum'])
            if type(f['default']) is int:
                valid = valid and int(v) == v
        elif kind == 'lines':
            valid = isinstance(v, list) and len(v) <= 30 and all(isinstance(s, str) and 0 < len(s) <= 200 for s in v)
        elif kind == 'tool-choices':
            # 勾选列表的值是工具名数组；不可选（disabled）项在这里就拦掉
            choices = f['choices'] or []
            selectable = {c['id'] for c in choices if not c.get('disabled')}
            valid = (isinstance(v, list) and len(v) <= 30
                     and all(isinstance(s, str) and 0 < len(s) <= 200 for s in v)
                     and all(s in selectable for s in v))
        else:
            valid = isinstance(v, str) and len(v) <= 8000
        if valid and f['key'] == 'privacy.excludedProcesses':
            valid = all(s.strip() and s.strip().casefold() != '.exe'
                        and not any(c in s for c in '\\/:*?"<>|') for s in v)
        if not valid:
            raise ValueError(f"{f['label']}：值或范围无效")
        if f['choices'] is not None and kind != 'tool-choices':
            allowed = [c['id'] if isinstance(c, dict) else c for c in f['choices']]
            if v not in allowed:
                raise ValueError(f"{f['label']}：请选择有效选项")


def save(section, expected, values):
    with settings_store._settings_lock:
        current = snapshot(section)
        if current['revision'] != expected:
            raise admin_store.EditConflict('配置已变化，请刷新后重试。')
        # Public responses omit credential-shaped keys. An untouched QQ password
        # field therefore arrives absent and means "keep the saved credential".
        values = dict(values)
        if section == 'qq':
            values.setdefault('token', '')
        _validate(current['fields'], values)
        if section == 'vision':
            vision = {key: value for key, value in values.items() if key != 'visionProviderId'}
            settings_store.save_vision_settings(vision)
            cfg = load_app_config()
            cfg['visionProviderId'] = values['visionProviderId']
            settings_store.save_app_config(cfg)
        elif section == 'recall':
            from personai.memory import embeddings as memory_embeddings
            memory_embeddings.save_settings(enabled=values['enabled'], record_enabled=values['recordEnabled'],
                embedding_enabled=values['embeddingEnabled'],
                provider_id=values['providerId'], model=values['model'],
                **{k: v for k, v in values.items() if k not in {'enabled', 'recordEnabled', 'embeddingEnabled', 'providerId', 'model'}})
        elif section == 'conversation-memory':
            from personai.memory import embeddings as memory_embeddings
            memory_embeddings.save_settings(**values)
        elif section == 'qq':
            from personai.channels.qq_channel import QQSettings, save_qq_settings
            save_qq_settings(QQSettings(values['enabled'], values['url'], values['bot_id'], values['owner_id'],
                                        friend_ids=tuple(values.get('friend_ids') or ()),
                                        friend_tools=tuple(values.get('friend_tools') or ()),
                                        group_ids=tuple(values.get('group_ids') or ()),
                                        group_tools=tuple(values.get('group_tools') or ()),
                                        group_at_only=values['group_at_only'],
                                        group_cooldown_seconds=values['group_cooldown_seconds'],
                                        emoji_enabled=values['emoji_enabled'],
                                        owner_access=values['owner_access']),
                             new_token=values['token'])
        else:
            if section == 'speech':
                from personai.speech.tts_engines import validate_tts_config
                errors = validate_tts_config(values) if values['voiceEnabled'] else []
                if errors:
                    raise ValueError('；'.join(errors))
            if section == 'appearance' and values['companionLive2D']:
                from pathlib import Path
                p = Path(values['companionLive2D'])
                if not p.is_file() or not p.name.endswith('.model3.json'):
                    raise ValueError('请选择存在的 Live2D .model3.json 文件')
            if section == 'execution':
                root_value = str(values.get('tools.workspaceRoot') or '').strip()
                if root_value:
                    from pathlib import Path
                    if not Path(root_value).expanduser().is_dir():
                        raise ValueError('工具工作区根目录必须是已存在的文件夹，或留空使用应用安装目录')
                from personai.tools.policy import validate_workspace_root
                for extra in values.get('tools.extraWorkspaceRoots') or []:
                    resolved_extra, reason = validate_workspace_root(str(extra))
                    if resolved_extra is None:
                        raise ValueError(f'额外可读目录「{extra}」：{reason}')
            cfg = load_app_config()
            for key, value in values.items():
                _set(cfg, key, value)
            settings_store.save_app_config(cfg)
            if section in ('permissions', 'execution'):
                # 内置工具的 handler 在注册时捕获一份 ToolsConfig（含 workspaceRoot /
                # allowedPaths），不重建的话改完工作区根目录这一轮仍然按旧根判断。
                from personai.tools.registry import invalidate_default_registry
                invalidate_default_registry()
        event_bus.publish('admin.settings_changed', {'section': section}, source='admin')
    if section == 'qq':
        from personai.services.plugin_host_service import get_application_plugins
        get_application_plugins().restart_qq()
    elif section == 'permissions':
        from personai.plugins.builtins.gal import GAL_PLUGIN_ID
        from personai.services.plugin_host_service import get_application_plugins
        get_application_plugins().restart(GAL_PLUGIN_ID)
    elif section == 'recall':
        from personai.services.local_embedding_service import get_local_embedding_service
        get_local_embedding_service().restart()
    return snapshot(section)
