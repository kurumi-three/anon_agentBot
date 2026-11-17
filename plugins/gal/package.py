"""What the installed Gal package provides to the core (decisions 0014, 0017, 0020).

Registered when the plugin service loads the Gal package, whether or not Gal
is enabled: its own admin page "系统 → Gal 陪玩" with the plugin switch, UI
automation and the process allowlist. Before 0020 these were three fields on
the core's "工具权限" page; with the core's own switches gone that page held
only Gal's, so the page went to Gal. Without Gal the page is not listed.
``register_package()`` returns the removal functions.
"""
from __future__ import annotations

FIELDS = (
    dict(key='plugins.gal.enabled', label='Gal 陪玩插件', default=True,
         hint='识别游戏窗口文字与状态的工具；关闭后这些工具和下面的界面自动化都不再提供。'),
    dict(key='tools.uiAutomation.enabled', label='界面自动化', default=False,
         hint='允许对白名单窗口点击和按键；白名单为空时拒绝所有操作。需要 Gal 陪玩插件开启。'),
    dict(key='tools.uiAutomation.allowedProcesses', label='允许操作的进程（每行一个进程名）', default=[], kind='lines',
         hint='例如 notes.exe。留空会拒绝所有自动化操作；支持名称前缀加 *，请填写需要操作的应用。'),
)
APPLY_HINT = '保存后重新读取 Gal 陪玩插件的开关；界面自动化与白名单在下一轮对话生效。'


def _load():
    # The core reads each dotted key (plugins.gal.enabled) by walking this
    # dict, so it is the app config itself, not a flat key -> value map.
    from personai.config import load_app_config
    return load_app_config(), {}


def _save(values):
    """Write the three values into app-config, keeping everything else."""
    from personai.common import settings_store
    from personai.config import load_app_config
    from personai.tools.registry import invalidate_default_registry
    cfg = load_app_config()
    for key, value in values.items():
        node = cfg
        parts = key.split('.')
        for part in parts[:-1]:
            if not isinstance(node.get(part), dict):
                node[part] = {}
            node = node[part]
        node[parts[-1]] = value
    settings_store.save_app_config(cfg)
    # The write tools are added on a table rebuild, which reads the switch.
    invalidate_default_registry()


def register_package(*, status, restart):
    """Register the Gal package's hooks. ``restart()`` re-reads the enabled
    switch after the page is saved; ``status`` is unused (Gal has no
    connection to report). On failure nothing stays registered."""
    from personai.plugins import package_hooks as hooks
    section = hooks.SettingsSection(name='gal', fields=FIELDS, apply_hint=APPLY_HINT,
                                    load=_load, save=_save, after_save=restart)
    page = hooks.AdminPage(id='gal', owner='builtin.gal', group='system', label='Gal 陪玩',
                           title='Gal 陪玩', description='识别游戏窗口，并在白名单窗口里点击和按键。',
                           settings='gal')
    return hooks.register_all(lambda: hooks.register_section(section),
                              lambda: hooks.register_page(page))
