"""Validated, headless settings shared by the browser and desktop runtime."""
from __future__ import annotations

import math
from dataclasses import asdict

from personai.admin import store as admin_store
from personai.common import event_bus, settings_store
from personai.config import atomic_write_json, get_personai_dir, load_app_config


def field(key, label, default, *, kind=None, choices=None, minimum=None, maximum=None, hint=''):
    return dict(key=key, label=label, default=default,
                kind=kind or ('boolean' if type(default) is bool else 'number' if type(default) in (float, int) else 'text'),
                choices=choices, minimum=minimum, maximum=maximum, hint=hint)


FIELDS = {
    'decision': [
        field('decision.enabled', '允许显式调用本地模型', False, hint='保留已安装模型与调用接口，供后续扩展使用；当前聊天和任务不会自动调用。'),
    ],
    'permissions': [
        field('tools.webAccess.enabled', '联网搜索与网页读取', False),
        field('tools.uiAutomation.enabled', '界面自动化', False, hint='允许对白名单窗口点击和按键。'),
        field('tools.selfConfig.enabled', '允许桌宠申请调整权限', False),
        field('tools.learnSkill.enabled', '自学技能', False),
    ],
    'behavior': [
        field('deskNotes.enabled', '书桌笺巡检', True),
        field('notifications.enabled', '系统通知', True),
        field('antiCheatAutoHidePet', '反作弊游戏自动隐藏桌宠', False),
    ],
    'execution': [
        field('scheduler.enabled', '定时任务', True),
        field('autoReview.enabled', '自动验收', False, hint='委托完成后额外调用评审模型。'),
        field('autoReview.readArtifacts', '验收时读取交付文件', False, hint='文件正文节选会发送给评审模型。'),
        field('agentSessionRetentionDays', '终态会话保留天数', 60, minimum=0, maximum=3650, hint='0 表示不自动清理。'),
    ],
    'memory': [
        field('autoMemoryEnabled', '自动提取长期记忆', True),
        field('conversationHabitsEnabled', '学习对话习惯', True),
    ],
    'vision': [
        field('visionProviderId', '带图聊天的视觉模型', '', kind='provider', hint='留空跟随屏幕感知模型。'),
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
        field('companionLive2D', 'Live2D model3.json 本机路径', '', hint='留空恢复默认形象；修改形象后重启桌宠。'),
    ],
    'recall': [
        field('enabled', '记录和召回过往对话', True),
        field('summaryEnabled', '长对话自动摘要', True, hint='压缩短期窗口外的历史，保留目标、决定、更正和待办；调用模型会产生用量。'),
        field('summaryProviderId', '摘要模型', '', kind='provider', hint='留空使用当前聊天模型，也可单独选择适合压缩的模型。'),
        field('summaryMinTurns', '摘要触发轮数', 6, minimum=2, maximum=16),
        field('summaryInputChars', '摘要原文预算（字符）', 12000, minimum=2000, maximum=32000, hint='历史达到此长度时也会触发；单次按此预算取完整轮次，特别长的单轮保留首尾并标记省略。'),
        field('summaryMaxChars', '摘要长度上限（字符）', 2400, minimum=400, maximum=2400),
        field('embeddingEnabled', '向量语义检索', False, hint='开启后会把对话文本发送至所选向量服务。关闭时使用本地关键词检索。'),
        field('providerId', '向量服务 Provider', '', kind='provider'),
        field('model', 'Embedding 模型名', ''),
        field('vectorBackend', '向量检索方式', 'auto', choices=[{'id': 'auto', 'label': '自动（优先 FAISS/HNSW）'}, {'id': 'exact', 'label': '精确扫描'}], hint='自动模式使用本地索引加速；未安装或索引不可用时回退完整扫描。'),
        field('similarityThreshold', '语义相似度门槛', .55, minimum=0, maximum=1, hint='越高越严格。关键词检索继续参与合并，建议用召回试搜检查效果。'),
    ],
    'qq': [
        field('enabled', '启用 QQ 私聊', False),
        field('url', 'NapCat WebSocket 地址', 'ws://127.0.0.1:3001'),
        field('bot_id', '机器人 QQ 号', ''),
        field('owner_id', '允许使用的 QQ 号', ''),
        field('token', 'Access Token', '', kind='password', hint='留空保留已存口令。'),
    ],
}

APPLY_HINTS = {
    'decision': '开关仅影响显式接口调用；程序启动、聊天和任务均不预热或自动调用本地模型。',
    'permissions': '后续工具调用使用新权限；已经执行的操作不会撤销。',
    'behavior': '通知和巡检在下次触发时读取新配置。',
    'execution': '定时任务和验收在下次触发时读取；会话保留天数在下次启动清理时生效。',
    'memory': '后续记忆提取和习惯学习使用新配置。',
    'vision': '桌宠运行时会重启屏幕感知；带图聊天在下次调用时使用新模型。',
    'speech': '朗读在下次播放时使用新配置；语音输入和持续监听设置请重启桌宠后使用。试听使用已保存配置。',
    'appearance': '桌面主题会更新；更换 Live2D 形象需重启桌宠。',
    'recall': '后续召回和摘要使用新配置；切换向量模型后需重新建立索引。',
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
    elif section == 'recall':
        from personai.memory import embeddings as memory_embeddings
        raw = memory_embeddings.load_settings()
        extra['status'] = memory_embeddings.status_text()
        extra['memory'] = memory_embeddings.diagnostics()
    elif section == 'qq':
        from personai.channels.qq_channel import load_qq_settings
        from personai.services.qq_channel_service import get_qq_channel_service
        raw = asdict(load_qq_settings(with_token=False))
        raw['token'] = ''
        extra['status'] = get_qq_channel_service().status()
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
        else:
            valid = isinstance(v, str) and len(v) <= 8000
        if not valid:
            raise ValueError(f"{f['label']}：值或范围无效")
        if f['choices'] is not None:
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
            memory_embeddings.save_settings(enabled=values['enabled'], embedding_enabled=values['embeddingEnabled'],
                provider_id=values['providerId'], model=values['model'],
                **{k: v for k, v in values.items() if k not in {'enabled', 'embeddingEnabled', 'providerId', 'model'}})
        elif section == 'qq':
            from personai.channels.qq_channel import QQSettings, save_qq_settings
            save_qq_settings(QQSettings(values['enabled'], values['url'], values['bot_id'], values['owner_id']), new_token=values['token'])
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
            cfg = load_app_config()
            for key, value in values.items():
                _set(cfg, key, value)
            settings_store.save_app_config(cfg)
            if section == 'permissions':
                from personai.tools.registry import invalidate_default_registry
                invalidate_default_registry()
        event_bus.publish('admin.settings_changed', {'section': section}, source='admin')
    if section == 'qq':
        from personai.services.qq_channel_service import get_qq_channel_service
        get_qq_channel_service().restart()
    return snapshot(section)
