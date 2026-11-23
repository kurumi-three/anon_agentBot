"""Validated, headless settings shared by the browser and desktop runtime."""
from __future__ import annotations

import math

from personai.admin import store as admin_store
from personai.common import event_bus, settings_store
from personai.config import atomic_write_json, load_app_config


def field(key, label, default, *, kind=None, choices=None, minimum=None, maximum=None, hint='', advanced=False):
    return dict(key=key, label=label, default=default,
                kind=kind or ('boolean' if type(default) is bool else 'number' if type(default) in (float, int) else 'text'),
                choices=choices, minimum=minimum, maximum=maximum, hint=hint, advanced=advanced)


FIELDS = {
    # 0020: the "工具权限" page is gone with the switches it held; Gal's three
    # fields moved to the Gal plugin's own page.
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
        field('tools.workspaceRoot', '工具工作区根目录', '', hint='新会话的默认目录，用于相对路径和工作区写入。留空时使用应用安装目录；已有会话保持原目录。普通文件读取限于所选工作区。访问其他项目请新建会话选择目录；写入由会话权限控制。'),
        field('tools.defaultPermissionPreset', '新会话默认权限', 'workspace-write',
              choices=[
                  {'id': 'workspace-write', 'label': '默认权限（工作区可读可写）'},
                  {'id': 'read-only', 'label': '仅只读（禁止写入工作区）'},
                  {'id': 'danger-full-access', 'label': '完全访问（需同时开启允许完全访问）'},
              ],
              hint='新建对话时自动使用的权限档位；选择完全访问时需同时开启高级设置中的「允许会话选择完全文件访问」。'),
        field('tools.maxRounds', '单轮最多工具步数', 8, minimum=1, maximum=12,
              hint='一次提问里模型最多能连续调用几轮工具。调太小会“读完就断”（轮数用尽，还没汇总）；调太大则会多花请求。默认 8。'),
        field('autoReview.enabled', '自动验收', False, hint='委托完成后额外调用评审模型。'),
        field('autoReview.readArtifacts', '验收时读取交付文件', False, hint='文件正文节选会发送给评审模型。'),
        field('tools.allowFullAccess', '允许会话选择完全文件访问', False,
              hint='默认关闭。开启后，新建会话可选择 danger-full-access，放宽普通文件的工作区边界，仍过滤凭据；同时永久关闭该会话联网工具。这是应用层策略，不是 OS 沙箱。',
              advanced=True),
        field('agentSessionRetentionDays', '终态会话保留天数', 60, minimum=0, maximum=3650, hint='0 表示不自动清理。', advanced=True),
        field('tools.readScope', '旧版工具读取范围', 'workspace',
              choices=[{'id': 'workspace', 'label': '仅工作区内（默认）'},
                       {'id': 'anywhere', 'label': '允许读取任意本地路径（类似编码助手，仍拒绝密钥文件）'}],
              hint='仅用于不绑定会话的旧版工具调用。受管会话使用自己的工作区策略，不受此开关扩权；旧版整机读取与联网工具不能同时使用。凭据规则始终生效。',
              advanced=True),
        field('tools.extraWorkspaceRoots', '旧版工具额外可读目录（每行一个绝对路径）', [], kind='lines',
              hint='仅用于不绑定会话的旧版工具调用；当前会话不会继承此列表，也不会通过聊天修改它。每行填一个已有项目目录，凭据和系统目录仍被拒绝。受管会话读取其他项目请新建会话选择目录。',
              advanced=True),
        field('tools.codexRunner.enabled', '启用外部 Codex Runner', False,
              hint='可选能力：把单助手任务交给本机 Codex CLI，在固定会话工作区内读取、修改和测试目标项目。Runner 不参与 PersonAI 自身代码开发。',
              advanced=True),
        field('tools.codexRunner.executable', 'Codex CLI 可执行文件', 'codex',
              hint='默认从 PATH 查找；也可填写 codex.exe 的绝对路径。',
              advanced=True),
        field('tools.codexRunner.timeoutSeconds', '外部 Runner 超时（秒）', 1800, minimum=30, maximum=3600, advanced=True),
    ],
    'memory': [
        field('autoMemoryEnabled', '自动提取长期记忆', True),
        field('conversationHabitsEnabled', '学习对话习惯', True),
        field('autoCommitMemory', '高置信度记忆自动入库', False,
              hint='开启后，置信度达标的提取记忆直接写入长期记忆，无需每次手动批准；低置信度候选仍留在待审核队列。'),
        field('autoCommitMinConfidence', '自动入库最低置信度', 0.85, minimum=0.7, maximum=1.0,
              hint='范围 0.70–1.00，默认 0.85。越高越谨慎。', advanced=True),
    ],
    'vision': [
        field('visionProviderId', '带图聊天的备用视觉模型', '', kind='provider', hint='主模型勾选“支持图片”时直接用主模型；未勾选时才使用这里的模型。留空沿用屏幕感知或已有视觉模型选择规则。'),
        field('enabled', '后台屏幕感知', False, hint='定时截图；发生变化时发送给所选视觉模型分析，保存文字摘要。'),
        field('vision_provider_id', '屏幕感知模型', '', kind='provider'),
        field('ocr_fallback_enabled', '本地 OCR 回退', False, advanced=True),
        field('interval_seconds', '截图间隔（秒）', 30, minimum=5, maximum=3600, advanced=True),
        field('min_change_threshold', '画面变化阈值', 0.05, minimum=0, maximum=1, advanced=True),
    ],
    'speech': [
        field('speechInputEnabled', '语音输入', True),
        field('speechAlwaysListeningEnabled', '持续监听麦克风', False),
        field('speechWakeWordRequired', '必须说唤醒词', False),
        field('speechWakeWords', '唤醒词（每行一个）', ['小喵', '悠小喵'], kind='lines'),
        field('voiceEnabled', '语音朗读', True),
        field('ttsEngine', '朗读引擎', 'edge', choices=['edge', 'gpt-sovits']),
        field('voiceName', 'Edge 音色', 'zh-CN-XiaoyiNeural'),
        field('speechBackend', '识别后端', 'sherpa-onnx', choices=['sherpa-onnx', 'openai-api'], advanced=True),
        field('speechProviderId', '语音识别 Provider', '', kind='provider', advanced=True),
        field('speechModel', '语音识别模型', 'whisper-1', advanced=True),
        field('speechLanguage', '识别语言', 'zh', advanced=True),
        field('speechSilenceSeconds', '静音结束时间（秒）', 1.6, minimum=0.4, maximum=5, advanced=True),
        field('speechMergeWindowSeconds', '连续语句合并窗口（秒）', 0.9, minimum=0, maximum=5, advanced=True),
        field('speechSilenceThreshold', '静音阈值', 0.018, minimum=0.001, maximum=0.2, advanced=True),
        field('speechKwsThreshold', '唤醒词阈值', 0.55, minimum=0.1, maximum=0.8, advanced=True),
        field('speechAdaptiveVad', '自适应语音检测', True, advanced=True),
        field('speechBargeInEnabled', '说话打断朗读', True, advanced=True),
        field('speechFollowupSeconds', '免唤醒续聊窗口（秒）', 8, minimum=0, maximum=300, advanced=True),
        field('voiceRate', 'Edge 语速', '+8%', advanced=True),
        field('ttsGptSovitsBaseUrl', 'GPT-SoVITS 地址', 'http://127.0.0.1:9880', advanced=True),
        field('ttsGptSovitsReferenceAudio', '参考音频的本机路径', '', advanced=True),
        field('ttsGptSovitsReferenceText', '参考音频文字', '', kind='multiline', advanced=True),
        field('ttsGptSovitsSpeed', 'GPT-SoVITS 语速', 1.0, minimum=0.5, maximum=2, advanced=True),
        field('ttsGptSovitsTextLanguage', '合成语言', 'zh', advanced=True),
        field('ttsGptSovitsPromptLanguage', '参考音频语言', 'zh', advanced=True),
        field('ttsGptSovitsTimeoutSeconds', '合成超时（秒）', 60, minimum=5, maximum=300, advanced=True),
    ],
    'appearance': [
        field('uiTheme.presetId', '主题配色', 'rose'),
        field('uiTheme.mode', '明暗模式', 'Auto', choices=['Auto', 'Light', 'Dark']),
        field('companionFps', '立绘帧率', 'smooth',
              choices=[{'id': 'ultra', 'label': '极致（全程 60 fps）'},
                       {'id': 'smooth', 'label': '流畅（空闲 30 / 动作 60 fps，默认）'},
                       {'id': 'standard', 'label': '标准（30 / 30 fps）'},
                       {'id': 'saver', 'label': '省电（15 / 30 fps）'}],
              hint='帧间隔不稳比帧率低更显卡顿；渲染跟不上时自动降一档。重启桌宠生效。',
              advanced=True),
        field('companionLive2D', 'Live2D model3.json 本机路径', '',
              hint='通常用下方“桌宠形象”导入和切换即可；这里可直接指定库外的模型。留空恢复默认形象；修改后重启桌宠。',
              advanced=True),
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
        field('summaryMinTurns', '摘要触发轮数', 6, minimum=2, maximum=16, advanced=True),
        field('summaryInputChars', '摘要原文预算（字符）', 12000, minimum=2000, maximum=32000, advanced=True),
        field('summaryMaxChars', '摘要长度上限（字符）', 2400, minimum=400, maximum=2400, advanced=True),
    ],
}

APPLY_HINTS = {
    'behavior': '通知和巡检在下次触发时读取新配置。',
    'privacy': '保存后约 2 秒内应用免打扰状态，截图前也会重新检查。可从托盘关闭后台屏幕感知或手动显示、隐藏桌宠；已发出的模型请求无法撤回。',
    'execution': '验收在下次触发时读取；会话保留天数在下次启动清理时生效；工具工作区根目录与外部 Runner 设置在新任务启动时生效。',
    'memory': '后续记忆提取和习惯学习使用新配置。',
    'vision': '桌宠运行时会重启屏幕感知；带图聊天在下次调用时使用新模型。',
    'speech': '朗读在下次播放时使用新配置；语音输入和持续监听设置请重启桌宠后使用。试听使用已保存配置。',
    'appearance': '桌面主题会更新；更换 Live2D 形象需重启桌宠。',
    'recall': '后续召回使用新配置；切换向量模型后需重新建立索引。',
    'conversation-memory': '后续会话使用新的压缩策略；原始对话记录不会被删除。',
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


def _plugin_section(section):
    """A settings page owned by an installed plugin package (decision 0014),
    registered when the plugin service loads the packages."""
    from personai.plugins import package_hooks
    from personai.services.plugin_host_service import get_application_plugins
    get_application_plugins()
    return package_hooks.section(section)


def _extra_fields(section):
    from personai.plugins import official, package_hooks
    from personai.services.plugin_host_service import get_application_plugins
    get_application_plugins()
    return [extra for extra in package_hooks.extra_fields(section) if official.is_available(extra.owner)]


def _plugin_field(f):
    return field(f['key'], f['label'], f['default'], kind=f.get('kind'), choices=f.get('choices'),
                 minimum=f.get('minimum'), maximum=f.get('maximum'), hint=f.get('hint', ''),
                 advanced=f.get('advanced', False))


def snapshot(section):
    owned = _plugin_section(section)
    if section not in FIELDS and owned is None:
        # A page of a plugin package that is not installed answers like any
        # unknown page; the diagnostics page says which plugins are missing.
        raise ValueError('未知配置页，或提供它的插件未安装')
    if owned is not None:
        fields = [_plugin_field(f) for f in owned.fields]
    else:
        # Fields an official plugin adds to a core page (decision 0017), after
        # the core's own, only while the plugin is loaded and still installed:
        # without it they would switch on nothing, and saving the page leaves
        # their stored values as they are.
        fields = [dict(f) for f in FIELDS[section]] + [
            _plugin_field(f) for extra in _extra_fields(section) for f in extra.fields]
    raw = load_app_config()
    extra = {}
    if owned is not None:
        raw, extra = owned.load()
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
            # Only plugin sections use this control; others get no choices.
            f['choices'] = owned.tool_choices(extra, f['key']) if owned and owned.tool_choices else []
    # A section may hash stored state (e.g. a credential marker), never a secret value.
    version = values
    if owned is not None and owned.revision_extra is not None:
        version = [values, owned.revision_extra()]
    return {'section': section, 'revision': admin_store.revision(version), 'fields': fields, 'values': values,
            'applyHint': owned.apply_hint if owned else APPLY_HINTS[section], **extra}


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
        # Public responses omit credential-shaped keys. An untouched password
        # field therefore arrives absent and means "keep the saved credential".
        values = dict(values)
        owned = _plugin_section(section)
        if owned is not None:
            for key, value in owned.absent_defaults.items():
                values.setdefault(key, value)
        _validate(current['fields'], values)
        if owned is not None:
            owned.save(values)
        elif section == 'vision':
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
                if (values.get('tools.defaultPermissionPreset') == 'danger-full-access'
                        and not values.get('tools.allowFullAccess')):
                    raise ValueError('将新会话默认权限设为「完全访问」前，请先在高级设置中开启「允许会话选择完全文件访问」')
            cfg = load_app_config()
            for key, value in values.items():
                _set(cfg, key, value)
            settings_store.save_app_config(cfg)
            if section == 'execution':
                # 内置工具的 handler 在注册时捕获一份 ToolsConfig（含 workspaceRoot /
                # allowedPaths），不重建的话改完工作区根目录这一轮仍然按旧根判断。
                from personai.tools.registry import invalidate_default_registry
                invalidate_default_registry()
        event_bus.publish('admin.settings_changed', {'section': section}, source='admin')
    if owned is not None and owned.after_save is not None:
        owned.after_save()
    for extra in _extra_fields(section) if owned is None else ():
        # A plugin whose switches are on this page re-reads them.
        if extra.after_save is not None:
            extra.after_save()
    if section == 'recall':
        from personai.services.local_embedding_service import get_local_embedding_service
        get_local_embedding_service().restart()
    return snapshot(section)
