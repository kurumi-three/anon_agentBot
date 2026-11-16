"""What the installed Gal package provides to the core (decisions 0014, 0017).

Registered when the plugin service loads the Gal package, whether or not Gal
is enabled: its three switches on the core's "工具权限" page. They follow the
package: without Gal they are not listed, and saving that page leaves their
stored values as they are. ``register_package()`` returns the removal
functions.
"""
from __future__ import annotations

FIELDS = (
    dict(key='plugins.gal.enabled', label='Gal 陪玩插件', default=True,
         hint='识别游戏窗口文字与状态的工具；关闭后这些工具和下面的界面自动化都不再提供。'),
    dict(key='tools.uiAutomation.enabled', label='界面自动化', default=False,
         hint='允许对白名单窗口点击和按键；白名单为空时拒绝所有操作。需要 Gal 陪玩插件开启。'),
    dict(key='tools.uiAutomation.allowedProcesses', label='允许操作的进程（每行一个进程名）', default=[], kind='lines',
         hint='例如 notes.exe。留空会拒绝所有自动化操作，也不能通过对话开启；支持名称前缀加 *，请填写需要操作的应用。'),
)


def register_package(*, status, restart):
    """Register the Gal package's hooks. ``restart()`` re-reads the enabled
    switch after the permissions page is saved; ``status`` is unused (Gal has
    no connection to report). On failure nothing stays registered."""
    from personai.plugins import package_hooks as hooks
    extra = hooks.ExtraFields(section='permissions', owner='builtin.gal', fields=FIELDS, after_save=restart)
    return hooks.register_all(lambda: hooks.register_fields(extra))
