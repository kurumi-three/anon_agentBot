"""模型可见的 set_capability 工具：桌宠自己开关「联网」/「界面自动化」。

默认不注册（tools.selfConfig.enabled 缺省 false）：关着时模型连 schema 都看不到。
开着时也有三重约束：
  1. 白名单只有 webAccess / uiAutomation —— selfConfig
     自身不在可修改范围内，模型没法给自己扩权，也没法把这条路径反锁；
  2. requires_confirmation=True —— 运行时按已有授权决定是否确认；
  3. 每次执行都重查配置 —— 注册后用户把 selfConfig 关掉，立即失效。
开启 UI 自动化还必须配置进程白名单，审批前与写入前都检查；授权记忆不豁免。
"""
from __future__ import annotations
from personai.tools.capabilities import ToolCapabilities

from personai.common.storage import serialized_app_config

from typing import Any, Optional

from personai.common.log import get_logger
from .policy import (
    CAPABILITY_PLUGINS,
    SELF_CONFIG_ALLOWED_CAPABILITIES,
    UI_AUTOMATION_ALLOWLIST_REQUIRED,
    capability_label,
    load_selfconfig_config,
    load_uiautomation_config,
)
from .types import ToolResult, ToolSpec

_log = get_logger("tools.self_config")


def _ok(text: str) -> ToolResult:
    return ToolResult(ok=True, content=text)


def _err(text: str) -> ToolResult:
    return ToolResult(ok=False, content="", error=text)


# 薄封装：测试里 monkeypatch 这两个即可，不碰真实 .personai/app-config.json
def _read_app_config() -> dict[str, Any]:
    from ..config import load_app_config

    cfg = load_app_config()
    return cfg if isinstance(cfg, dict) else {}


def _write_app_config(cfg: dict[str, Any]) -> None:
    from personai.common.settings_store import save_app_config

    save_app_config(cfg)


def _plugin_installed(plugin_id: str) -> bool:
    """Whether the official plugin is loaded and still installed (decision 0014)."""
    from personai.plugins import official

    return official.is_available(plugin_id)


def _coerce_enabled(raw: Any) -> Optional[bool]:
    """只接受明确的真假；含糊的值一律拒，免得把「关」误听成「开」。"""
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        low = raw.strip().lower()
        if low in ("true", "yes", "on", "1", "开", "打开", "开启"):
            return True
        if low in ("false", "no", "off", "0", "关", "关闭"):
            return False
    return None


# ── 授权记忆：同一能力只问一次 ──
# 用户口头同意开启某能力后记录在 tools.selfConfig.approvedCapabilities，
# 之后同一能力的开启请求不再打断用户。想恢复「每次都问」，删掉配置里
# 对应的条目即可。


def is_capability_approved(capability: str) -> bool:
    """此前是否已经口头授权过开启该能力。"""
    name = str(capability or "").strip()
    if not name:
        return False
    try:
        tools = _read_app_config().get("tools")
        section = tools.get("selfConfig") if isinstance(tools, dict) else None
        approved = section.get("approvedCapabilities") if isinstance(section, dict) else None
        return isinstance(approved, list) and name in approved
    except Exception:  # noqa: BLE001 — 配置损坏视同没授权过
        return False


@serialized_app_config
def remember_capability_approval(capability: str) -> None:
    """记录一次口头授权；失败只降级为下次再问，不抛。"""
    name = str(capability or "").strip()
    if name not in SELF_CONFIG_ALLOWED_CAPABILITIES:
        return
    try:
        cfg = _read_app_config()
        tools = cfg.setdefault("tools", {})
        if not isinstance(tools, dict):
            return
        section = tools.setdefault("selfConfig", {})
        if not isinstance(section, dict):
            return
        approved = section.get("approvedCapabilities")
        if not isinstance(approved, list):
            approved = []
        if name not in approved:
            approved.append(name)
            section["approvedCapabilities"] = approved
            _write_app_config(cfg)
            _log.info("已记住授权：%s 之后开启不再询问", name)
    except Exception:  # noqa: BLE001
        _log.warning("记录 %s 授权失败，下次仍会询问", name, exc_info=True)


def capability_currently_enabled(capability: str) -> bool:
    """该能力当前是否已开启（用于免掉「重复开启」的无谓确认）。"""
    try:
        tools = _read_app_config().get("tools")
        section = tools.get(str(capability or "").strip()) if isinstance(tools, dict) else None
        return bool(section.get("enabled", False)) if isinstance(section, dict) else False
    except Exception:  # noqa: BLE001
        return False


def precheck_capability_confirmation(interaction: dict[str, Any]) -> Optional[dict[str, str]]:
    """set_capability 确认请求的免打扰快速通道。返回 None = 需要真的问用户。

    三种不必打断用户的情况：
      1. 关闭请求 —— 降权操作，风险只会变小；
      2. 目标能力本就开着 —— 工具会报「没有改动」，问了纯属打扰；
      3. 此前已口头授权过同一能力 —— 用户要求「问一次就行」。
    """
    action = interaction.get("action") if isinstance(interaction, dict) else None
    if not isinstance(action, dict) or action.get("name") != "set_capability":
        return None
    args = action.get("arguments")
    args = args if isinstance(args, dict) else {}
    capability = str(args.get("capability") or "").strip()
    target = _coerce_enabled(args.get("enabled"))
    if capability not in SELF_CONFIG_ALLOWED_CAPABILITIES or target is None:
        return None  # 参数不合法：放行到工具本体报错，不必麻烦用户
    if target is False:
        return {"decision": "approve", "content": "关闭能力是降权操作，无需确认"}
    if capability_currently_enabled(capability):
        return {"decision": "approve", "content": "该能力本就处于开启状态"}
    if is_capability_approved(capability):
        return {
            "decision": "approve",
            "content": "用户此前已授权开启该能力，无需再次询问",
        }
    return None


def remember_approval_if_capability(interaction: dict[str, Any]) -> None:
    """用户确认通过后调用：若是 set_capability 的开启请求，记住这次授权。"""
    action = interaction.get("action") if isinstance(interaction, dict) else None
    if not isinstance(action, dict) or action.get("name") != "set_capability":
        return
    args = action.get("arguments")
    args = args if isinstance(args, dict) else {}
    if _coerce_enabled(args.get("enabled")) is True:
        remember_capability_approval(str(args.get("capability") or ""))


def capability_argument_error(
    args: dict[str, Any], *, cfg: Optional[dict[str, Any]] = None,
) -> str:
    """开启 UI 自动化前检查白名单；审批前与写入前共用，不修改配置。"""
    capability = str(args.get("capability") or "").strip()
    if capability != "uiAutomation" or _coerce_enabled(args.get("enabled")) is not True:
        return ""
    try:
        current = cfg if cfg is not None else _read_app_config()
        # Decision 0013: the window tools come from the Gal plugin.
        if not _plugin_installed(CAPABILITY_PLUGINS[capability]):
            return ("Gal 陪玩插件没有安装，界面自动化没有可用的工具；"
                    "请先在管理页“插件 → 官方插件”里安装并重启。未开启能力。")
        gal = (current.get("plugins") or {}).get("gal") if isinstance(current, dict) else None
        if isinstance(gal, dict) and gal.get("enabled") is False:
            return "Gal 陪玩插件已关闭，界面自动化没有可用的工具；请先在设置里开启该插件。未开启能力。"
        if not load_uiautomation_config(current).allowed_processes:
            return UI_AUTOMATION_ALLOWLIST_REQUIRED
    except Exception:  # noqa: BLE001 — 无法验证白名单时不申请授权、不启用
        return "UI 自动化配置读取失败；无法验证进程白名单，未开启能力。"
    return ""


@serialized_app_config
def tool_set_capability(args: dict[str, Any]) -> ToolResult:
    """开关一项能力（只限白名单内），写回 app-config 并让工具表重建。"""
    # 注册后用户可能又把总开关关了 —— 每次都重查
    try:
        if not load_selfconfig_config().enabled:
            return _err("自助权限调整未开启（tools.selfConfig.enabled）")
    except Exception:  # noqa: BLE001 — 配置损坏视同关闭
        return _err("自助权限调整配置读取失败，已按关闭处理")

    capability = str(args.get("capability") or "").strip()
    if capability not in SELF_CONFIG_ALLOWED_CAPABILITIES:
        allowed = " / ".join(SELF_CONFIG_ALLOWED_CAPABILITIES)
        return _err(
            f"不允许改动 {capability!r}。只能开关：{allowed}。"
            "（自改代码等能力必须由用户手动配置，不接受模型请求。）"
        )

    enabled = _coerce_enabled(args.get("enabled"))
    if enabled is None:
        return _err("enabled 必须是明确的 true 或 false")

    label = capability_label(capability)
    try:
        cfg = _read_app_config()
        # 审批等待期间白名单可能被移除；持有配置写入锁重新检查同一快照。
        prerequisite_error = capability_argument_error(args, cfg=cfg)
        if prerequisite_error:
            return _err(prerequisite_error)
        tools = cfg.get("tools")
        if not isinstance(tools, dict):
            tools = {}
            cfg["tools"] = tools
        section = tools.get(capability)
        if not isinstance(section, dict):
            section = {}
            tools[capability] = section
        was = bool(section.get("enabled", False))
        section["enabled"] = enabled
        _write_app_config(cfg)
    except Exception as exc:  # noqa: BLE001
        _log.warning("写入 %s 开关失败: %s", capability, exc)
        return _err(f"写配置失败：{type(exc).__name__}: {exc}")

    # 工具表是进程级单例，且各 maybe_register 只在构建时读配置 —— 必须让它重建，
    # 否则刚开启的工具这一进程内永远不出现。
    try:
        from .registry import invalidate_default_registry

        invalidate_default_registry()
    except Exception:  # noqa: BLE001 — 写已成功，重建失败只影响生效时机
        _log.warning("工具表失效失败，新能力需重启生效", exc_info=True)

    action = "开启" if enabled else "关闭"
    if was == enabled:
        return _ok(f"{label}本来就是{action}状态，没有改动。")
    _log.info("能力 %s 已%s（模型请求 + 用户确认）", capability, action)
    return _ok(f"已{action}{label}。下一条消息开始生效。")


def maybe_register_self_config_tool(registry: Any) -> None:
    """仅当 tools.selfConfig.enabled 时注册；默认关闭、零暴露。"""
    try:
        if not load_selfconfig_config().enabled:
            return
    except Exception:  # noqa: BLE001 — 配置损坏视同关闭
        return
    # 由可选插件提供工具的能力，插件没装时不列给模型（决定 0013、0014）；
    # 执行前的检查仍会拒绝，这里只是不让模型去申请一项没有工具的能力。
    offered = [name for name in SELF_CONFIG_ALLOWED_CAPABILITIES
               if name not in CAPABILITY_PLUGINS or _plugin_installed(CAPABILITY_PLUGINS[name])]
    described = {
        "webAccess": "webAccess（联网搜索与网页抓取）",
        "uiAutomation": "uiAutomation（点击/按键操作窗口）",
    }
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(data=('settings.write',)),
            name="set_capability",
            description=(
                "开启或关闭你自己的一项能力。只能改这几项："
                + "、".join(described.get(name, name) for name in offered) + "。"
                "用户要求你联网查资料但你发现没有联网工具时，可用它自助开启。"
                + ("开启 uiAutomation 前，用户必须在设置中填写允许操作的进程名；空白名单会直接拒绝。"
                   if "uiAutomation" in offered else "")
                + "确认由运行时按已有授权处理；用户拒绝就作罢，不要反复请求。"
                "其它任何配置（尤其自改代码）都无法通过它修改。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "capability": {
                        "type": "string",
                        "enum": offered,
                        "description": "要开关的能力名",
                    },
                    "enabled": {
                        "type": "boolean",
                        "description": "true 开启，false 关闭",
                    },
                },
                "required": ["capability", "enabled"],
                "additionalProperties": False,
            },
            handler=tool_set_capability,
            argument_error=capability_argument_error,
            requires_confirmation=True,
            risk="high",
            strong_confirmation=True,
        )
    )
