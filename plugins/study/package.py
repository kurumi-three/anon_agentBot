"""Settings section and admin page hooks for `builtin.study`."""
from __future__ import annotations

FIELDS = (
    dict(
        key="plugins.study.enabled",
        label="启用学习资料库插件",
        default=False,
        hint="开启后向助手提供教材 BM25 检索（search_study）与 PDF/Markdown 资料导入（import_study_material）；关闭后立即撤回这两个工具，配合 learning-system 技能一起使用。",
    ),
    dict(
        key="study.pdfEngine",
        label="PDF 解析引擎",
        default="auto",
        choices=[
            {"id": "auto", "label": "自动（检测到 MinerU 优先，否则回退 pypdf）"},
            {"id": "mineru", "label": "MinerU（推荐数学公式 / 双栏排版）"},
            {"id": "pypdf", "label": "pypdf（纯文字层，轻量快速）"},
        ],
        hint="导入 PDF 教材时使用的转换引擎；仅导入 Markdown 笔记时无需 PDF 引擎。",
    ),
    dict(
        key="study.mineruBackend",
        label="MinerU 后端模式",
        default="pipeline",
        advanced=True,
        hint="pipeline 兼容 CPU 且支持中文；hybrid-engine 需要较高显存。",
    ),
    dict(
        key="study.mineruLang",
        label="MinerU 识别语言",
        default="ch",
        advanced=True,
        hint="默认 ch（中英混合教材）。",
    ),
    dict(
        key="study.mineruCommand",
        label="MinerU 可执行文件路径（可选）",
        default="",
        advanced=True,
        hint="留空则自动查找 venv-mineru 或系统 PATH 中的 mineru。",
    ),
)

APPLY_HINT = "保存后立即切换学习资料库插件开关并更新工具表；PDF 解析设置将在下次导入资料时生效。"


def _load():
    from personai.config import load_app_config
    from .plugin import study_enabled

    cfg = dict(load_app_config())
    plugins = dict(cfg.get("plugins") or {})
    study_plugin = dict(plugins.get("study") or {})
    if not isinstance(study_plugin.get("enabled"), bool):
        study_plugin["enabled"] = study_enabled()
    plugins["study"] = study_plugin
    cfg["plugins"] = plugins
    return cfg, {}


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
        name="study",
        fields=FIELDS,
        apply_hint=APPLY_HINT,
        load=_load,
        save=_save,
        after_save=restart,
    )
    page = hooks.AdminPage(
        id="study",
        owner="builtin.study",
        group="system",
        label="学习资料库",
        title="学习资料库",
        description="按需启用教材检索与 PDF/Markdown 资料导入工具，并配置 MinerU / pypdf 解析选项。",
        settings="study",
    )
    return hooks.register_all(
        lambda: hooks.register_section(section),
        lambda: hooks.register_page(page),
    )
