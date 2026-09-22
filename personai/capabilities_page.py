"""设置中心 · 能力开关页。

把散落在 app-config.json 里的能力开关做成可点的 UI——此前只能手改 JSON：
桌宠工具（联网/UI 自动化/自助权限/自学技能）、桌宠空间（书桌笺/验收）、
语音（打断朗读/免唤醒续聊）、其他（反作弊自动隐藏/视觉模型）。

改动即存（原子写 app-config）；tools.* 的开关顺手让工具表失效，
下一条消息就按新配置注册/收回工具。
"""
from __future__ import annotations

from typing import Any, Callable, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    InfoBar,
    InfoBarPosition,
    SpinBox,
    SubtitleLabel,
    SwitchButton,
)

from . import settings_ui as sui
from .config import load_app_config
from .log import get_logger
from .settings_store import save_app_config

_log = get_logger("capabilities_page")


def _get_nested(cfg: dict, path: str) -> Any:
    node: Any = cfg
    for key in path.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node


def _set_nested(cfg: dict, path: str, value: Any) -> None:
    keys = path.split(".")
    node = cfg
    for key in keys[:-1]:
        child = node.get(key)
        if not isinstance(child, dict):
            child = {}
            node[key] = child
        node = child
    if value is None:
        node.pop(keys[-1], None)
    else:
        node[keys[-1]] = value


class _ToggleRow(QWidget):
    """一行开关：标题 + 说明 + SwitchButton。"""

    def __init__(
        self,
        title: str,
        caption: str,
        on_changed: Callable[[bool], None],
    ) -> None:
        super().__init__()
        self._on_changed = on_changed
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 6)
        layout.setSpacing(12)

        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        text_col.addWidget(BodyLabel(title))
        cap = CaptionLabel(caption)
        cap.setWordWrap(True)
        text_col.addWidget(cap)
        layout.addLayout(text_col, 1)

        self.switch = SwitchButton()
        self.switch.checkedChanged.connect(self._emit)
        layout.addWidget(self.switch, 0, Qt.AlignmentFlag.AlignRight)

    def _emit(self, checked: bool) -> None:
        self._on_changed(bool(checked))

    def set_checked_silently(self, checked: bool) -> None:
        self.switch.blockSignals(True)
        self.switch.setChecked(bool(checked))
        self.switch.blockSignals(False)


class CapabilitiesPage(QWidget):
    """能力开关：读写 app-config，改动即存。"""

    # (配置路径, 默认值, 标题, 说明)
    _TOGGLES: tuple[tuple[str, bool, str, str], ...] = (
        (
            "decision.enabled",
            False,
            "本地能力建议",
            "从已启用工具和插件的描述自动判断相关性，只给建议，不隐藏工具或代替授权。可关闭并由主模型自行选择；需装 requirements-decision.txt，本地模型会额外占用内存，启动时后台预热。",
        ),
        (
            "tools.webAccess.enabled",
            False,
            "联网工具",
            "web_search / web_fetch：搜索与抓取网页正文（内网与元数据地址始终拒绝）。",
        ),
        (
            "tools.uiAutomation.enabled",
            False,
            "界面自动化",
            "允许向白名单窗口发送点击/按键（galgame 自动游玩等）。",
        ),
        (
            "tools.selfConfig.enabled",
            False,
            "自助权限调整",
            "桌宠可请求开关「联网/界面自动化」，经你语音同意后生效；同一能力只问一次。",
        ),
        (
            "tools.learnSkill.enabled",
            False,
            "自学技能",
            "learn_skill：内容过安全审查、你口头确认后写入 knowledge/learned/。",
        ),
        (
            "deskNotes.enabled",
            True,
            "书桌笺巡检",
            "往 .personai/desk/ 丢便签自动变任务卡并开工，结果写回文件。",
        ),
        (
            "autoReview.enabled",
            False,
            "自动验收",
            "委托执行完成后先让独立评审节点审一遍（额外一次模型调用）；结论进验收记录，你随时可改判。",
        ),
        (
            "autoReview.readArtifacts",
            False,
            "自动验收读取交付文件",
            "评审时附上本次委托最近 5 份 .md/.txt 交付文件的正文节选（每份最多 3000 字），只读与收据指纹一致的文件；正文会发给评审模型。",
        ),
        (
            "speechBargeInEnabled",
            True,
            "说话打断朗读",
            "桌宠朗读时喊唤醒词可立刻打断它，直接说下一句（需 KWS 模型）。",
        ),
        (
            "antiCheatAutoHidePet",
            False,
            "反作弊游戏自动隐藏",
            "检测到内核级反作弊游戏进程在跑时把桌宠藏起来（截图暂停始终生效）。",
        ),
        (
            "notifications.enabled",
            True,
            "系统通知",
            "任务跑完、日记写好等时机通过系统通知提醒（走托盘气泡）。",
        ),
        (
            "scheduler.enabled",
            True,
            "定时任务",
            "按时发提醒 / 写日记 / 派活；任务清单在 .personai/scheduled-tasks.json。",
        ),
    )

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("capabilitiesPage")
        self._rows: dict[str, _ToggleRow] = {}
        self._build_ui()
        self.refresh()

    # ── UI ──

    def _panel(self, name: str, title: str) -> tuple[QWidget, QVBoxLayout]:
        panel = QWidget()
        panel.setObjectName(name)
        panel.setStyleSheet(sui.panel_qss(name))
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(4)
        layout.addWidget(BodyLabel(title))
        return panel, layout

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(*sui.page_margins())
        root.setSpacing(sui.page_spacing())

        root.addWidget(SubtitleLabel("能力开关"))
        hint = CaptionLabel(
            "所有改动即时保存到 app-config.json；工具类开关下一条消息生效。"
            "关闭时模型连对应工具都看不到。"
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

        groups = (
            ("capsToolsPanel", "桌宠工具", ("decision.enabled", "tools.webAccess.enabled", "tools.uiAutomation.enabled", "tools.selfConfig.enabled", "tools.learnSkill.enabled")),
            ("capsSpacePanel", "桌宠空间", ("deskNotes.enabled", "autoReview.enabled", "autoReview.readArtifacts", "scheduler.enabled", "notifications.enabled")),
            ("capsVoicePanel", "语音", ("speechBargeInEnabled",)),
            ("capsMiscPanel", "其他", ("antiCheatAutoHidePet",)),
        )
        toggle_map = {path: (default, title, caption) for path, default, title, caption in self._TOGGLES}
        for panel_name, panel_title, paths in groups:
            panel, layout = self._panel(panel_name, panel_title)
            for path in paths:
                default, title, caption = toggle_map[path]
                row = _ToggleRow(
                    title,
                    caption,
                    lambda checked, p=path: self._save_toggle(p, checked),
                )
                self._rows[path] = row
                layout.addWidget(row)
            if panel_name == "capsVoicePanel":
                layout.addWidget(self._build_followup_row())
            if panel_name == "capsMiscPanel":
                layout.addWidget(self._build_vision_row())
            root.addWidget(panel)

        root.addStretch(1)

    def _build_followup_row(self) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 6, 0, 6)
        layout.setSpacing(12)
        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        text_col.addWidget(BodyLabel("免唤醒续聊窗口（秒）"))
        cap = CaptionLabel("桌宠回复后这段时间内近讲可直接接话；默认 8 秒，0 = 每句都要唤醒。")
        cap.setWordWrap(True)
        text_col.addWidget(cap)
        layout.addLayout(text_col, 1)
        self.followup_spin = SpinBox()
        self.followup_spin.setRange(0, 300)
        self.followup_spin.setSingleStep(5)
        self.followup_spin.editingFinished.connect(self._save_followup)
        layout.addWidget(self.followup_spin, 0, Qt.AlignmentFlag.AlignRight)
        return row

    def _build_vision_row(self) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 6, 0, 6)
        layout.setSpacing(12)
        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        text_col.addWidget(BodyLabel("视觉模型"))
        cap = CaptionLabel(
            "带图请求（吐槽看画面等）用的模型；默认跟随「屏幕感知」里选的视觉模型。"
        )
        cap.setWordWrap(True)
        text_col.addWidget(cap)
        layout.addLayout(text_col, 1)
        self.vision_combo = ComboBox()
        self.vision_combo.setMinimumWidth(200)
        self.vision_combo.currentIndexChanged.connect(self._save_vision)
        layout.addWidget(self.vision_combo, 0, Qt.AlignmentFlag.AlignRight)
        return row

    # ── 读取 ──

    def refresh(self) -> None:
        cfg = load_app_config()
        for path, default, _title, _caption in self._TOGGLES:
            value = _get_nested(cfg, path)
            self._rows[path].set_checked_silently(
                bool(value) if value is not None else default
            )

        self.followup_spin.blockSignals(True)
        try:
            self.followup_spin.setValue(int(cfg.get("speechFollowupSeconds", 8)))
        except (TypeError, ValueError):
            self.followup_spin.setValue(8)
        self.followup_spin.blockSignals(False)

        self._reload_vision_combo(cfg)

    def _reload_vision_combo(self, cfg: dict) -> None:
        self.vision_combo.blockSignals(True)
        self.vision_combo.clear()
        self.vision_combo.addItem("跟随屏幕感知", userData="")
        current = str(cfg.get("visionProviderId") or "")
        selected = 0
        try:
            from .provider_client import load_providers

            for idx, provider in enumerate(load_providers(), start=1):
                self.vision_combo.addItem(
                    f"{provider.name}（{provider.model}）", userData=provider.id
                )
                if provider.id == current:
                    selected = idx
        except Exception as e:  # noqa: BLE001
            _log.warning("载入模型列表失败: %s", e)
        self.vision_combo.setCurrentIndex(selected)
        self.vision_combo.blockSignals(False)

    # ── 保存 ──

    def _save(self, mutate: Callable[[dict], None], *, tools_changed: bool) -> None:
        try:
            cfg = load_app_config()
            mutate(cfg)
            save_app_config(cfg)
        except Exception as e:  # noqa: BLE001
            _log.warning("保存能力开关失败: %s", e)
            InfoBar.error(
                "保存失败", str(e), duration=4000,
                position=InfoBarPosition.TOP, parent=self,
            )
            self.refresh()
            return
        if tools_changed:
            try:
                from .tools.registry import invalidate_default_registry

                invalidate_default_registry()
            except Exception:  # noqa: BLE001
                _log.warning("工具表失效失败，需重启生效", exc_info=True)
        InfoBar.success(
            "已保存", "工具类改动下一条消息生效",
            duration=2000, position=InfoBarPosition.TOP, parent=self,
        )

    def _save_toggle(self, path: str, checked: bool) -> None:
        self._save(
            lambda cfg: _set_nested(cfg, path, bool(checked)),
            tools_changed=path.startswith("tools."),
        )

    def _save_followup(self) -> None:
        seconds = int(self.followup_spin.value())
        self._save(
            lambda cfg: cfg.__setitem__("speechFollowupSeconds", seconds),
            tools_changed=False,
        )

    def _save_vision(self, _index: int) -> None:
        provider_id = str(self.vision_combo.currentData() or "")
        self._save(
            lambda cfg: _set_nested(cfg, "visionProviderId", provider_id or None),
            tools_changed=False,
        )
