"""Tool allowing the assistant to directly embody and control its Live2D desktop avatar."""
from __future__ import annotations

from typing import Any

from personai.common.companion_control import (
    dispatch_companion_command,
    get_companion_capabilities,
)
from .capabilities import ToolCapabilities
from .types import ToolResult, ToolSpec

CONTROL_LIVE2D_TOOL = "control_live2d"
VALID_ACTIONS = frozenset(
    {"idle", "waving", "cheerful", "serious", "shy", "thinking", "nod", "shake", "tilt", "bounce"}
)
MAX_BUBBLE_CHARS = 32


def _resolve_candidate(query: str, candidates: list[str]) -> str | None:
    clean = query.strip()
    if not clean:
        return None
    if clean in candidates:
        return clean
    lower = clean.lower()
    for item in candidates:
        if item.lower() == lower:
            return item
    matches = [item for item in candidates if lower in item.lower() or item.lower() in lower]
    return matches[0] if len(matches) == 1 else None


def control_live2d_spec() -> ToolSpec:
    def handle(args: dict[str, Any]) -> ToolResult:
        caps = get_companion_capabilities()
        if not caps.get("available"):
            return ToolResult(False, "", "当前未运行桌面桌宠窗口，无法控制 Live2D 立绘。")

        known_toggles: list[str] = list(caps.get("toggles") or [])
        known_exprs: list[str] = list(caps.get("expressions") or [])
        command: dict[str, Any] = {}
        summary_parts: list[str] = []

        emotion = str(args.get("emotion") or "").strip()
        if emotion:
            command["emotion"] = emotion
            summary_parts.append(f"情绪={emotion}")

        raw_expr = str(args.get("expression") or "").strip()
        if raw_expr:
            if raw_expr.lower() in {"clear", "none", "default", "默认", "恢复"}:
                command["expression"] = ""
                summary_parts.append("清除叠加表情")
            elif known_exprs:
                matched_expr = _resolve_candidate(raw_expr, known_exprs)
                if matched_expr is None:
                    return ToolResult(
                        False,
                        "",
                        f"当前模型不存在表情「{raw_expr}」。可用表情：{'、'.join(known_exprs)}",
                    )
                command["expression"] = matched_expr
                summary_parts.append(f"表情={matched_expr}")
            else:
                command["expression"] = raw_expr
                summary_parts.append(f"表情={raw_expr}")

        action = str(args.get("action") or "").strip().lower()
        if action:
            if action not in VALID_ACTIONS:
                return ToolResult(
                    False,
                    "",
                    f"不支持的动作「{action}」。可选：{', '.join(sorted(VALID_ACTIONS))}",
                )
            command["action"] = action
            summary_parts.append(f"动作={action}")

        if bool(args.get("reset_toggles")):
            command["reset_toggles"] = True
            summary_parts.append("恢复默认装扮")

        for field_key, label in (("enable_toggles", "开启装扮"), ("disable_toggles", "关闭装扮")):
            raw_list = args.get(field_key)
            if not raw_list:
                continue
            if not isinstance(raw_list, list):
                return ToolResult(False, "", f"{field_key} 必须是字符串数组。")
            resolved_list: list[str] = []
            for item in raw_list:
                name = str(item or "").strip()
                if not name:
                    continue
                if known_toggles:
                    matched = _resolve_candidate(name, known_toggles)
                    if matched is None:
                        return ToolResult(
                            False,
                            "",
                            f"当前模型不存在装扮/道具开关「{name}」。可用开关：{'、'.join(known_toggles)}",
                        )
                    resolved_list.append(matched)
                else:
                    resolved_list.append(name)
            if resolved_list:
                command[field_key] = resolved_list
                summary_parts.append(f"{label}={'、'.join(resolved_list)}")

        bubble = str(args.get("bubble") or "").strip()
        if bubble:
            clipped = bubble[:MAX_BUBBLE_CHARS]
            command["bubble"] = clipped
            summary_parts.append(f"头顶气泡=「{clipped}」")

        if "scale" in args and args["scale"] is not None:
            try:
                scale_val = float(args["scale"])
            except (TypeError, ValueError):
                return ToolResult(False, "", "scale 必须是 0.65 ~ 1.60 之间的数字。")
            scale_val = round(min(max(scale_val, 0.65), 1.60), 2)
            command["scale"] = scale_val
            summary_parts.append(f"缩放={round(scale_val * 100)}%")

        if "half_body_dock" in args and args["half_body_dock"] is not None:
            dock = bool(args["half_body_dock"])
            command["half_body_dock"] = dock
            summary_parts.append("开启半身贴任务栏" if dock else "恢复全身立绘")

        if not command:
            return ToolResult(False, "", "请至少传入一项要执行的控制参数（如 emotion、expression、action、enable_toggles 等）。")

        dispatch_companion_command(command)
        return ToolResult(True, "已同步到桌面桌宠：" + "，".join(summary_parts))

    return ToolSpec(
        name=CONTROL_LIVE2D_TOOL,
        display_name="控制桌宠立绘",
        description=(
            "实时控制桌面 Live2D 桌宠的表情、情绪、肢体/头部动作、服装配件开关、头顶微气泡、立绘大小或半身贴任务栏模式。"
            "当用户让你换装/脱穿外套帽子/拿手机/记笔记/做表情/点头摇头挥手/调整大小，或在桌面互动中你想主动用生动神态回应时调用。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "emotion": {
                    "type": "string",
                    "description": "语义情绪词，如：开心、害羞、生气、难过、惊讶、无奈、得意、调皮、平静（平静=清除情绪）",
                },
                "expression": {
                    "type": "string",
                    "description": "当前模型具体的 .exp3 原生表情名（如 星星眼、晕晕眼、哭哭、黑脸、扶脸、前倾），传 clear 清除叠加表情",
                },
                "action": {
                    "type": "string",
                    "enum": sorted(VALID_ACTIONS),
                    "description": "动作或头部手势：waving(挥手)、cheerful(雀跃)、shy(害羞)、serious(认真)、nod(点头)、shake(摇头)、tilt(歪头)、bounce(轻跳)、idle(待机)",
                },
                "enable_toggles": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "要开启的装扮/配件/道具名列表（如 ['隐藏外套']、['看手机']、['记笔记']）",
                },
                "disable_toggles": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "要关闭的装扮/配件/道具名列表（如 ['隐藏外套']、['看手机']）",
                },
                "reset_toggles": {
                    "type": "boolean",
                    "description": "是否清空所有手动装扮开关、恢复模型默认外观",
                },
                "bubble": {
                    "type": "string",
                    "description": f"可选：在桌宠头顶轻弹 2 秒的简短互动台词（最多 {MAX_BUBBLE_CHARS} 字）",
                },
                "scale": {
                    "type": "number",
                    "description": "可选：立绘缩放比例（0.65 ~ 1.60，1.0 为标准大小）",
                },
                "half_body_dock": {
                    "type": "boolean",
                    "description": "可选：true=开启半身贴底吸附任务栏，false=恢复全身模式",
                },
            },
            "additionalProperties": False,
        },
        handler=handle,
        capabilities=ToolCapabilities(),
        untrusted_output=False,
        remote_guest_allowed=False,
    )
