"""Settings section and admin page hooks for `builtin.bilibili`."""
from __future__ import annotations

FIELDS = (
    dict(
        key="plugins.bilibili.enabled",
        label="启用 B 站冲浪与深度互动插件",
        default=True,
        hint="开启后向助手提供 B 站找片看视频、草稿/自动留评、点赞投币收藏、关注 UP 主、刷关注动态与发动态等全部 B 站能力；关闭后撤回全部 B 站工具。",
    ),
    dict(
        key="plugins.bilibili.maxDailyCoins",
        label="每日最多投币枚数（0 = 不投币）",
        default=2,
        kind="number",
        min=0,
        max=10,
        hint="控制每天给高共鸣视频投币的上限以保护硬币余额；设为 0 则不投币。",
    ),
    dict(
        key="plugins.bilibili.maxDailyDynamics",
        label="每日最多发布动态条数（0 = 不发动态）",
        default=2,
        kind="number",
        min=0,
        max=10,
        hint="限制每日自主发个人动态的上限以防触发 B 站风控；设为 0 则不主动发动态。",
    ),
)

APPLY_HINT = "保存后立即重读 B 站深度互动插件开关与每日安全配额；B 站登录 Cookie（SESSDATA / bili_jct）与「观察日常」共用。"


def _load():
    from personai.config import load_app_config

    return load_app_config(), {}


def _save(values):
    from personai.common import settings_store
    from personai.config import load_app_config
    from personai.tools.registry import invalidate_default_registry

    cfg = load_app_config()
    for key, value in values.items():
        node = cfg
        parts = key.split(".")
        for part in parts[:-1]:
            if not isinstance(node.get(part), dict):
                node[part] = {}
            node = node[part]
        node[parts[-1]] = value
    settings_store.save_app_config(cfg)
    invalidate_default_registry()


def register_package(*, status, restart):
    from personai.plugins import package_hooks as hooks

    section = hooks.SettingsSection(
        name="bilibili",
        fields=FIELDS,
        apply_hint=APPLY_HINT,
        load=_load,
        save=_save,
        after_save=restart,
    )
    page = hooks.AdminPage(
        id="bilibili",
        owner="builtin.bilibili",
        group="system",
        label="B站深度互动",
        title="B站深度互动",
        description="管理 B 站账号的三连互动、关注动态、个人动态发布与每日防风控配额。",
        settings="bilibili",
    )
    return hooks.register_all(
        lambda: hooks.register_section(section),
        lambda: hooks.register_page(page),
    )
