"""Validated, headless settings shared by the browser and desktop runtime."""
from __future__ import annotations

import math
import os
import re
import subprocess
import sys

from personai.admin import store as admin_store
from personai.common import event_bus, settings_store
from personai.config import atomic_write_json, get_personai_dir, load_app_config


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
        field('updates.checkEnabled', '自动检查新版本', True,
              hint='打开管理后台时向 GitHub Releases 查询是否有新版本（仅读取公开版本信息，不上传任何本机数据）。'),
        field('composer.busySendMode', '繁忙时的发送行为', 'queue',
              choices=[
                  {'id': 'queue', 'label': '排队发送'},
                  {'id': 'steer', 'label': '插话发送'},
              ],
              hint='智能体运行时 Enter 键和发送按钮的行为；Ctrl/Cmd + Enter 使用另一行为。'),
    ],
    'privacy': [
        field('privacy.fullscreenDoNotDisturb', '全屏免打扰', False,
              hint='全屏时自动隐藏桌宠并暂停后台屏幕感知，退出全屏后恢复。'),
        field('privacy.excludedProcesses', '截图排除应用', [], kind='lines',
              hint='前台为列表中的应用时暂停后台截图，窗口截图工具也会拒绝这些应用。'),
    ],
    'execution': [
        field('tools.workspaceRoot', '工具工作区根目录', '', hint='未指定项目时使用的目录。桌宠空间优先沿用最近选中的项目；此处留空则回退到应用安装目录。读取其他项目的普通文件可直接给绝对路径，写入由会话权限控制。'),
        field('tools.defaultPermissionPreset', '新会话默认权限', 'workspace-write',
              choices=[
                  {'id': 'workspace-write', 'label': '默认权限（工作区可读可写）'},
                  {'id': 'read-only', 'label': '仅只读（禁止写入工作区）'},
                  {'id': 'danger-full-access', 'label': '完全访问（需同时开启允许完全访问）'},
              ],
              hint='新建对话使用此档位。在「日常偏好」选择完全访问并确认后，系统会同时启用完全文件访问。'),
        field('tools.allowFullAccess', '允许会话选择完全文件访问', False,
              hint='启用后，会话可选择完全访问，直接执行命令、读写工作区外的普通文件，并使用联网工具。敏感凭据与 PersonAI 数据目录仍受保护。',
              advanced=True),
        field('agentSessionRetentionDays', '终态会话保留天数', 60, minimum=0, maximum=3650, hint='超过天数的已结束会话在启动时自动清理（保留长期记忆）；0 表示不按天数清理。', advanced=True),
        field('agentSessionMaxCount', '终态会话最多保留条数', 200, minimum=0, maximum=5000, hint='已结束会话总数超过此上限时，启动时自动删除最早的会话（保留长期记忆）；0 表示不限条数。', advanced=True),
        field('tools.codexRunner.enabled', '启用外部 Codex Runner', False,
              hint='可选能力：把单助手任务交给本机 Codex CLI，在固定会话工作区内读取、修改和测试目标项目。Runner 不参与 PersonAI 自身代码开发。',
              advanced=True),
        field('tools.codexRunner.executable', 'Codex CLI 可执行文件', 'codex',
              hint='默认从 PATH 查找；也可填写 codex.exe 的绝对路径。',
              advanced=True),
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
        field('uiTheme.presetId', '主题配色', 'personai'),
        field('uiTheme.mode', '明暗模式', 'Auto', choices=[
            {'id': 'Auto', 'label': '跟随系统'},
            {'id': 'Light', 'label': '浅色'},
            {'id': 'Dark', 'label': '深色'},
        ]),
        field('companionLive2DEnabled', '启用 Live2D 动态立绘渲染', True,
              hint='关闭后立即隐藏桌面悬浮桌宠并释放 Live2D 渲染开销（工作台、托盘、QQ 机器人照常运行）；已选模型路径会保留，随时可重新开启。'),
        field('webEngineRenderer', '工作台渲染模式', 'gpu',
              choices=[{'id': 'gpu', 'label': '显卡加速（Direct3D 11，流畅推荐）'},
                       {'id': 'software', 'label': 'CPU 软渲染（仅出现花屏/残块时切换）'}],
              hint='使用显卡 Direct3D 11 渲染桌宠空间，显著降低滚动与输入卡顿；切换后重启桌宠生效。',
              advanced=True),
        field('companionFps', '立绘帧率', 'smooth',
              choices=[{'id': 'ultra', 'label': '极致（全程 60 fps）'},
                       {'id': 'smooth', 'label': '流畅（空闲 30 / 动作 60 fps，默认）'},
                       {'id': 'standard', 'label': '标准（30 / 30 fps）'},
                       {'id': 'saver', 'label': '省电（15 / 30 fps）'}],
              hint='帧间隔不稳比帧率低更显卡顿；渲染跟不上时自动降一档。切换后即时生效。',
              advanced=True),
        field('companionLive2D', 'Live2D model3.json 本机路径', '',
              hint='通常用下方“桌宠形象”导入和切换即可；这里可直接指定库外的模型。留空恢复默认形象；切换后即时生效。',
              advanced=True),
    ],
    'recall': [
        field('enabled', '召回过往对话', True, hint='关闭后不向聊天注入历史片段；仍可管理和试搜。'),
        field('recordEnabled', '保存过往对话', True, hint='关闭后停止新增对话片段；已有记忆保留。'),
        field('summaryEnabled', '长对话自动摘要', True, hint='压缩短期窗口外的历史，保留目标、决定、更正和待办；调用模型会产生用量。', advanced=True),
        field('summaryProviderId', '摘要模型', '', kind='provider', hint='留空使用当前聊天模型，也可单独选择适合压缩的模型。', advanced=True),
    ],
    'conversation-memory': [
        field('summaryEnabled', '自动压缩当前会话', True, hint='只整理本会话较早内容，完整对话仍保留；会调用模型并计入用量。'),
        field('summaryProviderId', '摘要模型', '', kind='provider', hint='留空使用当前聊天模型。'),
    ],
}

APPLY_HINTS = {
    'behavior': '通知和巡检在下次触发时读取新配置。',
    'privacy': '保存后生效，桌宠显示状态约 2 秒内更新。',
    'execution': '验收在下次触发时读取；会话保留天数在下次启动清理时生效；工具工作区根目录与外部 Runner 设置在新任务启动时生效。',
    'vision': '桌宠运行时会重启屏幕感知；带图聊天在下次调用时使用新模型。',
    'speech': '朗读在下次播放时使用新配置；语音输入和持续监听设置请重启桌宠后使用。试听使用已保存配置。',
    'appearance': '桌面主题、Live2D 渲染开关与帧率会立即更新；切换工作台渲染模式需重启桌宠生效。',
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
    result = field(f['key'], f['label'], f['default'], kind=f.get('kind'), choices=f.get('choices'),
                   minimum=f.get('minimum'), maximum=f.get('maximum'), hint=f.get('hint', ''),
                   advanced=f.get('advanced', False))
    if 'linePattern' in f:
        result.update(linePattern=f['linePattern'], lineHint=f['lineHint'])
    return result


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
        raw = dict(memory_embeddings.load_settings())
        if section == 'recall':
            extra['status'] = memory_embeddings.status_text()
            extra['memory'] = memory_embeddings.diagnostics()
    elif section == 'appearance':
        from personai.desktop import theme_presets
        raw['uiTheme'] = theme_presets.load_ui_theme()
        fields[0]['choices'] = [{'id': p['id'], 'label': p['label']} for p in theme_presets.preset_options()]
        fields[0]['default'] = theme_presets.DEFAULT_PRESET_ID
    values = {f['key']: _get(raw, f['key'], f['default']) for f in fields}
    from personai.providers.model_config import is_embedding_or_rerank_model, is_non_chat_model
    providers = settings_store.load_provider_settings().providers
    for f in fields:
        if f['kind'] == 'provider':
            is_speech_field = section == 'speech' and f['key'] == 'speechProviderId'
            exclude = is_embedding_or_rerank_model if is_speech_field else is_non_chat_model
            f['choices'] = [{'id': '', 'label': '跟随默认 / 未配置'}] + [
                {'id': p['id'], 'label': p.get('name') or p['id']}
                for p in providers
                if p.get('enabled', True) and not exclude(p.get('model', ''), p.get('name', ''))
            ]
            if is_speech_field:
                saved = values['speechProviderId']
                if saved and all(choice['id'] != saved for choice in f['choices']):
                    f['choices'].append({'id': saved, 'label': '已停用或移除的服务', 'disabled': True})
        elif f['kind'] == 'tool-choices':
            # Only plugin sections use this control; others get no choices.
            f['choices'] = owned.tool_choices(extra, f['key']) if owned and owned.tool_choices else []
    # A section may hash stored state (e.g. a credential marker), never a secret value.
    version = values
    if owned is not None and owned.revision_extra is not None:
        version = [values, owned.revision_extra()]
    return {'section': section, 'revision': admin_store.revision(version), 'fields': fields, 'values': values,
            'applyHint': owned.apply_hint if owned else APPLY_HINTS[section], **extra}


def _validate(fields, values, saved):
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
            if not isinstance(v, list):
                raise admin_store.ConfigFieldError(f, '请每行填写一项。')
            if f.get('linePattern'):
                pattern = re.compile(f['linePattern'])
                for index, item in enumerate(v, start=1):
                    if not isinstance(item, str) or not pattern.fullmatch(item.strip()):
                        raise admin_store.ConfigFieldError(f, f"第 {index} 行：{f['lineHint']}")
            elif len(v) > 30:
                raise admin_store.ConfigFieldError(f, '最多可填写 30 行。')
            valid = all(isinstance(s, str) and 0 < len(s) <= 200 for s in v)
        elif kind == 'tool-choices':
            if not isinstance(v, list) or not all(isinstance(name, str) and name for name in v):
                raise admin_store.ConfigFieldError(f, '请从工具列表中选择。')
            if len(set(v)) != len(v):
                raise admin_store.ConfigFieldError(f, '列表中有重复的工具，请重新选择。')
            selectable = {c['id'] for c in f['choices'] or [] if not c.get('disabled')}
            # Keep existing preferences across registry changes. Only selectable
            # tools may be newly granted. Removal is always permitted.
            previous = set(saved.get(f['key']) or ())
            if any(name not in selectable and name not in previous for name in v):
                raise admin_store.ConfigFieldError(f, '所选工具已停用或不在可用列表中，请重新选择。')
            valid = True
        else:
            valid = isinstance(v, str) and len(v) <= 8000
        if valid and f['key'] == 'privacy.excludedProcesses':
            valid = all(s.strip() and s.strip().casefold() != '.exe'
                        and not any(c in s for c in '\\/:*?"<>|') for s in v)
        if not valid:
            raise admin_store.ConfigFieldError(f, '值或范围无效')
        if f['choices'] is not None and kind != 'tool-choices':
            # Local ASR can retain its previous API provider even after that provider was removed.
            keep_inactive_provider = f['key'] == 'speechProviderId' and values.get('speechBackend') == 'sherpa-onnx'
            allowed = [c['id'] if isinstance(c, dict) else c for c in f['choices']
                       if not isinstance(c, dict) or not c.get('disabled') or keep_inactive_provider]
            if v not in allowed:
                raise admin_store.ConfigFieldError(f, '请选择有效选项')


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
        _validate(current['fields'], values, current['values'])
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
            memory_embeddings.save_settings(
                enabled=values['enabled'],
                record_enabled=values['recordEnabled'],
                summaryEnabled=values['summaryEnabled'],
                summaryProviderId=values['summaryProviderId'],
            )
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
                if (values.get('tools.defaultPermissionPreset') == 'danger-full-access'
                        and not values.get('tools.allowFullAccess')):
                    raise ValueError('新会话默认使用「完全访问」时需要开启「允许会话选择完全文件访问」。如需关闭，请先在「日常偏好」更改默认权限。')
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


def _launch_editor(path):
    """Open *path* in the host OS default text editor."""
    if os.name == 'nt':
        try:
            os.startfile(str(path))
        except OSError:
            subprocess.Popen(['notepad.exe', str(path)])
    elif sys.platform == 'darwin':
        subprocess.Popen(['open', '-t', str(path)])
    else:
        subprocess.Popen(['xdg-open', str(path)])


def open_config_file() -> dict:
    """Ensure ``app-config.json`` exists and open it in the native editor."""
    path = get_personai_dir() / 'app-config.json'
    if not path.is_file():
        with settings_store._settings_lock:
            if not path.is_file():
                atomic_write_json(path, load_app_config())
    try:
        _launch_editor(path)
    except OSError as exc:
        raise ValueError(f'无法打开配置文件：{exc}') from None
    return {'opened': True, 'path': str(path)}
