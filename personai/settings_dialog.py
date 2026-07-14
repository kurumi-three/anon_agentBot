"""模型设置页（PySide6 + qfluentwidgets）。

原为独立 QDialog，现改造成「设置中心」FluentWindow 的一个子页面（QWidget）。
只换外观（Fluent 控件 + SettingCard），持久化与业务逻辑保持不变；
`.personai/*.json` 读写格式不变（语言无关接口，与 sidecar 解耦）。
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QSize, Signal
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QMessageBox,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    ListWidget,
    PrimaryPushButton,
    PushButton,
    SettingCard,
    SettingCardGroup,
    SpinBox,
    SubtitleLabel,
    SwitchSettingCard,
)
from qfluentwidgets import FluentIcon as FIF

from .provider_edit_dialog import PROVIDER_TYPES, ProviderEditDialog
from .settings_store import (
    load_provider_settings,
    load_vision_settings,
    save_provider_settings,
    save_vision_settings,
)
from . import settings_ui as sui

PROVIDER_ITEM_HEIGHT = 82


class ModelSettingsPage(QWidget):
    """模型 Provider 配置页（设置中心子页面）。

    列表 / 分配 / 语音与感知在此页；添加与编辑模型走独立对话框 ProviderEditDialog。
    """

    # 保存时若屏幕感知配置有改动则 emit，外层据此重启 vision_watcher 让其立即生效。
    vision_settings_changed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("modelSettingsPage")
        self._settings = load_provider_settings()
        self._vision = load_vision_settings()
        app_cfg = self._settings.app_config
        self._speech = {
            "enabled": bool(app_cfg.get("speechInputEnabled", True)),
            "backend": app_cfg.get("speechBackend") or "sherpa-onnx",
            "always_listening": bool(
                app_cfg.get("speechAlwaysListeningEnabled", False)
            ),
            "wake_required": bool(app_cfg.get("speechWakeWordRequired", False)),
            "wake_words": app_cfg.get("speechWakeWords") or ["小喵", "悠小喵"],
            "provider_id": app_cfg.get("speechProviderId"),
            "model": app_cfg.get("speechModel") or "whisper-1",
            "language": app_cfg.get("speechLanguage") or "zh",
        }
        self._build_ui()
        self._refresh_provider_list()
        self._refresh_provider_combos()
        self._refresh_vision_section()
        self._refresh_speech_section()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(*sui.page_margins())
        root.setSpacing(sui.page_spacing())

        header = QVBoxLayout()
        header.setSpacing(4)
        header.addWidget(SubtitleLabel("模型与能力"))
        head_hint = CaptionLabel(
            "管理已接入的模型，并配置屏幕感知、语音输入与桌宠形象。"
            "添加/编辑模型会打开独立窗口。"
        )
        head_hint.setWordWrap(True)
        header.addWidget(head_hint)
        root.addLayout(header)

        content = QHBoxLayout()
        content.setSpacing(18)

        # —— 左：已配置的模型列表 ——
        left_panel = QWidget()
        left_panel.setObjectName("modelListPanel")
        left_panel.setStyleSheet(sui.panel_qss("modelListPanel"))
        left = QVBoxLayout(left_panel)
        left.setContentsMargins(14, 14, 14, 12)
        left.setSpacing(10)

        left_title = QHBoxLayout()
        left_title.addWidget(BodyLabel("已配置的模型"))
        left_title.addStretch(1)
        self.provider_count_label = CaptionLabel("")
        left_title.addWidget(self.provider_count_label)
        left.addLayout(left_title)

        self.provider_list = ListWidget()
        self.provider_list.itemDoubleClicked.connect(self._on_provider_double_clicked)
        self.provider_list.setStyleSheet(sui.list_widget_qss())
        left.addWidget(self.provider_list, 1)

        list_buttons = QHBoxLayout()
        list_buttons.setSpacing(8)
        self.new_btn = PrimaryPushButton(FIF.ADD, "添加模型")
        self.new_btn.clicked.connect(self._open_new_provider_dialog)
        self.edit_btn = PushButton(FIF.EDIT, "编辑")
        self.edit_btn.clicked.connect(self._open_edit_provider_dialog)
        self.delete_btn = PushButton(FIF.DELETE, "删除")
        self.delete_btn.clicked.connect(self._delete_selected)
        list_buttons.addWidget(self.new_btn)
        list_buttons.addWidget(self.edit_btn)
        list_buttons.addWidget(self.delete_btn)
        left.addLayout(list_buttons)
        list_hint = CaptionLabel("双击列表项可快速编辑")
        left.addWidget(list_hint)

        content.addWidget(left_panel, 2)

        # —— 右：模型分配 + 屏幕感知 + 语音 + 形象 ——
        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        right_scroll.setStyleSheet(
            "QScrollArea{background:transparent; border:none;}"
            "QScrollBar:vertical{background:transparent;width:8px;}"
            "QScrollBar::handle:vertical{background:rgba(128,128,128,90);border-radius:4px;}"
            "QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0;}"
        )
        right_host = QWidget()
        right_host.setStyleSheet("background:transparent;")
        right = QVBoxLayout(right_host)
        right.setContentsMargins(0, 0, 4, 0)
        right.setSpacing(14)

        assign = SettingCardGroup("默认模型", right_host)
        self.default_combo = ComboBox()
        card = SettingCard(
            FIF.ROBOT, "当前使用的模型", "聊天、任务画布和帮手协作都会优先使用它"
        )
        self.default_combo.setMinimumWidth(260)
        card.hBoxLayout.addWidget(self.default_combo)
        card.hBoxLayout.addSpacing(12)
        assign.addSettingCard(card)
        right.addWidget(assign)
        self.default_combo.currentIndexChanged.connect(self._on_assignment_changed)

        self._build_vision_section(right)
        self._build_speech_section(right)
        self._build_avatar_section(right)
        right.addStretch(1)

        right_scroll.setWidget(right_host)
        content.addWidget(right_scroll, 3)
        root.addLayout(content, 1)

        bottom_host = QWidget()
        bottom_host.setObjectName("modelSettingsBottomBar")
        bottom_host.setStyleSheet(sui.bottom_bar_qss("modelSettingsBottomBar"))
        bottom = QHBoxLayout(bottom_host)
        bottom.setContentsMargins(14, 10, 14, 10)
        bottom.setSpacing(12)
        self.status_label = CaptionLabel("修改后点「保存」写入磁盘")
        save_btn = PrimaryPushButton(FIF.SAVE, "保存设置")
        save_btn.setMinimumWidth(120)
        save_btn.clicked.connect(self._save)
        bottom.addWidget(self.status_label, 1)
        bottom.addWidget(save_btn)
        root.addWidget(bottom_host)

    def _build_vision_section(self, parent: QVBoxLayout) -> None:
        """屏幕感知（vision_watcher）配置：开关 / 间隔 / 使用哪个 vision 模型。"""
        group = SettingCardGroup("屏幕感知", self)

        self.vision_switch_card = SwitchSettingCard(
            FIF.VIEW,
            "启用屏幕感知",
            "定时截图，让助手知道你在看什么（命中反作弊游戏时自动暂停）",
        )

        self.vision_interval_card = SettingCard(
            FIF.STOP_WATCH, "截图间隔", "两次截图之间的等待时间"
        )
        self.vision_interval = SpinBox()
        self.vision_interval.setRange(5, 600)
        self.vision_interval.setSuffix(" 秒")
        self.vision_interval.setMinimumWidth(140)
        self.vision_interval_card.hBoxLayout.addWidget(self.vision_interval)
        self.vision_interval_card.hBoxLayout.addSpacing(16)

        self.vision_provider_card = SettingCard(
            FIF.PHOTO, "使用模型", "需支持图像（vision）的模型，如 gpt-4o-mini；仅写入摘要不存原图"
        )
        self.vision_provider_combo = ComboBox()
        self.vision_provider_combo.setMinimumWidth(240)
        self.vision_provider_card.hBoxLayout.addWidget(self.vision_provider_combo)
        self.vision_provider_card.hBoxLayout.addSpacing(16)

        group.addSettingCard(self.vision_switch_card)
        group.addSettingCard(self.vision_interval_card)
        group.addSettingCard(self.vision_provider_card)
        parent.addWidget(group)

    def _build_speech_section(self, parent: QVBoxLayout) -> None:
        group = SettingCardGroup("语音输入", self)
        self.speech_switch_card = SwitchSettingCard(
            FIF.MICROPHONE,
            "启用麦克风说话",
            "点击聊天框麦克风后直接说话，停顿后自动识别发送",
        )
        self.speech_always_switch_card = SwitchSettingCard(
            FIF.MICROPHONE,
            "常驻监听",
            "无需点击按钮；说“小喵”或“悠小喵”后开始对话",
        )
        self.speech_wake_required_card = SwitchSettingCard(
            FIF.MICROPHONE,
            "必须使用唤醒词",
            "关闭后，识别到有效说话就直接发送；开启可减少环境声音误触",
        )
        wake_card = SettingCard(
            FIF.EDIT, "唤醒词", "多个词用逗号分隔，环境对话未命中时会被忽略"
        )
        self.speech_wake_words_input = LineEdit()
        self.speech_wake_words_input.setMinimumWidth(240)
        self.speech_wake_words_input.setPlaceholderText("小喵, 悠小喵")
        wake_card.hBoxLayout.addWidget(self.speech_wake_words_input)
        wake_card.hBoxLayout.addSpacing(16)
        backend_card = SettingCard(
            FIF.MICROPHONE, "识别方式", "本地模式不上传录音；说完停顿约 1 秒自动发送"
        )
        self.speech_backend_combo = ComboBox()
        self.speech_backend_combo.addItem("本地 sherpa-onnx（推荐）", userData="sherpa-onnx")
        self.speech_backend_combo.addItem("OpenAI 兼容语音 API", userData="openai-api")
        self.speech_backend_combo.setMinimumWidth(240)
        backend_card.hBoxLayout.addWidget(self.speech_backend_combo)
        backend_card.hBoxLayout.addSpacing(16)
        provider_card = SettingCard(
            FIF.ROBOT, "转写 Provider", "需支持 OpenAI 兼容 /audio/transcriptions 接口"
        )
        self.speech_provider_combo = ComboBox()
        self.speech_provider_combo.setMinimumWidth(240)
        provider_card.hBoxLayout.addWidget(self.speech_provider_combo)
        provider_card.hBoxLayout.addSpacing(16)

        model_card = SettingCard(
            FIF.MUSIC, "转写模型", "常用 whisper-1 或 gpt-4o-mini-transcribe"
        )
        self.speech_model_input = LineEdit()
        self.speech_model_input.setMinimumWidth(240)
        self.speech_model_input.setPlaceholderText("whisper-1")
        model_card.hBoxLayout.addWidget(self.speech_model_input)
        model_card.hBoxLayout.addSpacing(16)

        group.addSettingCard(self.speech_switch_card)
        group.addSettingCard(self.speech_always_switch_card)
        group.addSettingCard(self.speech_wake_required_card)
        group.addSettingCard(wake_card)
        group.addSettingCard(backend_card)
        group.addSettingCard(provider_card)
        group.addSettingCard(model_card)
        parent.addWidget(group)

    def _build_avatar_section(self, parent: QVBoxLayout) -> None:
        """主桌宠形象：选一个 Live2D 模型(.model3.json)；留空用内置 Doro 立绘。

        路径写进 app-config.json 的 companionLive2D（随 _save 一并落盘），下次启动生效。
        """
        group = SettingCardGroup("桌宠形象", self)
        self.avatar_card = SettingCard(
            FIF.PALETTE,
            "主桌宠 Live2D 模型",
            self._avatar_card_content(),
        )
        self.avatar_status = CaptionLabel("")
        self.avatar_status.setMinimumWidth(112)
        self.avatar_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.avatar_check_btn = PushButton("检查")
        self.avatar_check_btn.clicked.connect(self._check_companion_live2d)
        self.avatar_pick_btn = PushButton("选择…")
        self.avatar_pick_btn.clicked.connect(self._pick_companion_live2d)
        self.avatar_clear_btn = PushButton("清除")
        self.avatar_clear_btn.clicked.connect(self._clear_companion_live2d)
        self.avatar_card.hBoxLayout.addWidget(self.avatar_status)
        self.avatar_card.hBoxLayout.addSpacing(8)
        self.avatar_card.hBoxLayout.addWidget(self.avatar_check_btn)
        self.avatar_card.hBoxLayout.addSpacing(8)
        self.avatar_card.hBoxLayout.addWidget(self.avatar_pick_btn)
        self.avatar_card.hBoxLayout.addSpacing(8)
        self.avatar_card.hBoxLayout.addWidget(self.avatar_clear_btn)
        self.avatar_card.hBoxLayout.addSpacing(16)
        group.addSettingCard(self.avatar_card)
        self._refresh_avatar_card()
        parent.addWidget(group)

    def _avatar_card_content(self) -> str:
        path = self._settings.app_config.get("companionLive2D")
        if isinstance(path, str) and path.strip():
            return path
        return "未设置 · 使用内置 Doro 立绘"

    def _live2d_model_status(self) -> tuple[str, str, str]:
        """返回 (状态文案, tone, 详情)，只做轻量文件/JSON 校验。"""
        raw = self._settings.app_config.get("companionLive2D")
        if not isinstance(raw, str) or not raw.strip():
            return "默认立绘", "muted", "当前使用内置 Doro 立绘。"
        path = Path(raw)
        if not path.name.lower().endswith(".model3.json"):
            return "格式错误", "danger", "请选择以 .model3.json 结尾的 Live2D 模型配置文件。"
        if not path.is_file():
            return "文件不存在", "danger", "当前路径不存在，启动时会回退到内置 Doro 立绘。"
        try:
            model_config = json.loads(path.read_text("utf-8"))
        except (json.JSONDecodeError, OSError) as e:
            return "JSON 错误", "danger", f"模型配置无法读取或解析：{e}"
        if not isinstance(model_config, dict):
            return "JSON 错误", "danger", "模型配置顶层必须是 JSON 对象。"
        if not isinstance(model_config.get("FileReferences"), dict):
            return "可解析", "warning", "JSON 可解析，但缺少 FileReferences；启动时仍可能回退。"
        return "可用", "good", "基础校验通过。重启桌宠后会尝试加载这个 Live2D 模型。"

    def _set_avatar_status(self, text: str, tone: str) -> None:
        self.avatar_status.setText(text)
        self.avatar_status.setStyleSheet(sui.pill_style(tone))

    def _refresh_avatar_card(self) -> None:
        status, tone, _detail = self._live2d_model_status()
        self.avatar_card.setContent(self._avatar_card_content())
        self._set_avatar_status(status, tone)

    def _check_companion_live2d(self) -> None:
        status, tone, detail = self._live2d_model_status()
        self._refresh_avatar_card()
        if tone == "good":
            InfoBar.success("模型检查通过", detail, parent=self, position=InfoBarPosition.TOP, duration=3000)
        elif tone == "warning":
            InfoBar.warning("模型检查提醒", detail, parent=self, position=InfoBarPosition.TOP, duration=4500)
        else:
            InfoBar.error("模型检查失败", detail, parent=self, position=InfoBarPosition.TOP, duration=4500)

    def _pick_companion_live2d(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 Live2D 模型 (.model3.json)", "",
            "Live2D 模型 (*.model3.json);;所有文件 (*.*)",
        )
        if not path:
            return
        self._settings.app_config["companionLive2D"] = path
        save_app_config(self._settings.app_config)
        self._refresh_avatar_card()
        InfoBar.success(
            "已设置桌宠形象", "已保存路径；重启桌宠后生效。", parent=self,
            position=InfoBarPosition.TOP, duration=3000,
        )

    def _clear_companion_live2d(self) -> None:
        self._settings.app_config.pop("companionLive2D", None)
        save_app_config(self._settings.app_config)
        self._refresh_avatar_card()
        InfoBar.success(
            "已恢复内置立绘", "重启桌宠后生效。", parent=self,
            position=InfoBarPosition.TOP, duration=3000,
        )

    def _refresh_vision_section(self) -> None:
        """初始化时把磁盘里的屏幕感知配置完整回填到 UI（启用/间隔/模型下拉）。

        注意：只在 __init__ 调一次。之后绝不要再调它回填启用/间隔，否则会把
        用户未保存的勾选重置回旧值（曾导致「勾了启用 → 保存后又变回未启用」）。
        provider 列表增删只调 _refresh_vision_provider_combo()。
        """
        self.vision_switch_card.setChecked(bool(self._vision.get("enabled", False)))
        self.vision_interval.setValue(int(self._vision.get("interval_seconds", 30)))
        self._refresh_vision_provider_combo()

    def _refresh_vision_provider_combo(self) -> None:
        """只重建「使用模型」下拉，让它跟 providers 列表同步。

        保留用户当前未保存的选择；下拉为空时（首次）回退到磁盘里的值。
        不触碰启用框/间隔——那两项的用户改动必须保住。
        """
        combo = self.vision_provider_combo
        prior = combo.currentData() if combo.count() else None
        want = prior if isinstance(prior, str) else (self._vision.get("vision_provider_id") or "")

        combo.blockSignals(True)
        combo.clear()
        combo.addItem("（用第一个启用的模型）", userData="")
        for p in self._settings.providers:
            name = p.get("name") or p.get("id") or "未命名模型"
            model = p.get("model") or "未指定模型"
            combo.addItem(f"{name} ({model})", userData=p.get("id") or "")
        idx = combo.findData(want or "")
        combo.setCurrentIndex(max(idx, 0))
        combo.blockSignals(False)

    def _collect_vision_from_ui(self) -> dict[str, Any]:
        provider = self.vision_provider_combo.currentData()
        return {
            "enabled": self.vision_switch_card.isChecked(),
            "interval_seconds": self.vision_interval.value(),
            "vision_provider_id": provider if isinstance(provider, str) and provider else None,
        }

    def _refresh_speech_section(self) -> None:
        self.speech_switch_card.setChecked(bool(self._speech.get("enabled", True)))
        self.speech_always_switch_card.setChecked(
            bool(self._speech.get("always_listening", False))
        )
        self.speech_wake_required_card.setChecked(
            bool(self._speech.get("wake_required", False))
        )
        wake_words = self._speech.get("wake_words") or ["小喵", "悠小喵"]
        if isinstance(wake_words, str):
            wake_text = wake_words
        else:
            wake_text = ", ".join(str(x) for x in wake_words)
        self.speech_wake_words_input.setText(wake_text)
        idx = self.speech_backend_combo.findData(
            self._speech.get("backend") or "sherpa-onnx"
        )
        self.speech_backend_combo.setCurrentIndex(max(idx, 0))
        self.speech_model_input.setText(str(self._speech.get("model") or "whisper-1"))
        self._refresh_speech_provider_combo()

    def _refresh_speech_provider_combo(self) -> None:
        combo = self.speech_provider_combo
        prior = combo.currentData() if combo.count() else None
        want = (
            prior
            if isinstance(prior, str)
            else (self._speech.get("provider_id") or "")
        )
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("（使用默认模型 Provider）", userData="")
        for p in self._settings.providers:
            name = p.get("name") or p.get("id") or "未命名模型"
            model = p.get("model") or "未指定模型"
            combo.addItem(f"{name} ({model})", userData=p.get("id") or "")
        idx = combo.findData(want or "")
        combo.setCurrentIndex(max(idx, 0))
        combo.blockSignals(False)

    def _collect_speech_from_ui(self) -> dict[str, Any]:
        provider = self.speech_provider_combo.currentData()
        wake_words = [
            x.strip()
            for x in self.speech_wake_words_input.text().replace("，", ",").split(",")
            if x.strip()
        ]
        return {
            "enabled": self.speech_switch_card.isChecked(),
            "always_listening": self.speech_always_switch_card.isChecked(),
            "wake_required": self.speech_wake_required_card.isChecked(),
            "wake_words": wake_words or ["小喵", "悠小喵"],
            "backend": self.speech_backend_combo.currentData() or "sherpa-onnx",
            "provider_id": (
                provider if isinstance(provider, str) and provider else None
            ),
            "model": self.speech_model_input.text().strip() or "whisper-1",
            "language": "zh",
        }

    def _refresh_provider_list(self, *, select_id: str | None = None) -> None:
        keep_id = select_id
        if keep_id is None:
            item = self.provider_list.currentItem()
            if item is not None:
                keep_id = item.data(Qt.ItemDataRole.UserRole)
        self.provider_list.blockSignals(True)
        self.provider_list.clear()
        current_row = -1
        for idx, p in enumerate(self._settings.providers):
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, p.get("id"))
            item.setSizeHint(QSize(0, PROVIDER_ITEM_HEIGHT))
            self.provider_list.addItem(item)
            self.provider_list.setItemWidget(item, self._provider_list_widget(p))
            if p.get("id") == keep_id:
                current_row = idx
        if current_row >= 0:
            self.provider_list.setCurrentRow(current_row)
        self.provider_list.blockSignals(False)
        n = len(self._settings.providers)
        if hasattr(self, "provider_count_label"):
            self.provider_count_label.setText(f"{n} 个" if n else "暂无")

    def _provider_type_label(self, provider_type: str | None) -> str:
        for value, label in PROVIDER_TYPES:
            if value == provider_type:
                return label
        return provider_type or "OpenAI compatible"

    def _assignment_ids(self) -> dict[str, str | None]:
        def combo_value(combo: ComboBox, fallback: str | None) -> str | None:
            if hasattr(self, "default_combo") and combo.count():
                value = combo.currentData()
                return value if isinstance(value, str) and value else None
            return fallback

        return {
            "默认": combo_value(self.default_combo, self._settings.selected_provider_id),
        }

    def _provider_assignment_labels(self, provider_id: str | None) -> list[str]:
        if not provider_id:
            return []
        return [label for label, assigned_id in self._assignment_ids().items() if assigned_id == provider_id]

    def _provider_list_text(self, provider: dict[str, Any]) -> str:
        provider_id = provider.get("id")
        name = provider.get("name") or provider_id or "未命名模型"
        model = provider.get("model") or "未指定模型"
        state = "启用" if provider.get("enabled", True) else "停用"
        protocol = self._provider_type_label(provider.get("type"))
        assignments = self._provider_assignment_labels(provider_id)
        assignment_text = " · ".join(assignments) if assignments else "未分配"
        return f"{name}    [{state}] [{assignment_text}]\n{model} · {protocol}"

    def _provider_list_widget(self, provider: dict[str, Any]) -> QWidget:
        provider_id = provider.get("id")
        name = provider.get("name") or provider_id or "未命名模型"
        model = provider.get("model") or "未指定模型"
        protocol = self._provider_type_label(provider.get("type"))
        enabled = bool(provider.get("enabled", True))
        assignments = self._provider_assignment_labels(provider_id)
        c = sui.colors()

        row = QWidget()
        row.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.setStyleSheet("background:transparent;")
        layout = QVBoxLayout(row)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.setSpacing(5)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)
        name_label = QLabel(self._compact_provider_text(name, 20))
        name_label.setToolTip(name)
        name_label.setStyleSheet(
            f"font-size:13px; font-weight:600; color:{c['text']}; background:transparent;"
        )
        top.addWidget(name_label, 1)
        state_label = QLabel("启用" if enabled else "停用")
        state_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        state_label.setStyleSheet(sui.pill_style("good" if enabled else "muted"))
        top.addWidget(state_label)
        layout.addLayout(top)

        model_label = QLabel(self._compact_provider_text(f"{model} · {protocol}", 36))
        model_label.setToolTip(f"{model} · {protocol}")
        model_label.setStyleSheet(
            f"font-size:11.5px; color:{c['text_secondary']}; background:transparent;"
        )
        layout.addWidget(model_label)

        chips = QHBoxLayout()
        chips.setContentsMargins(0, 0, 0, 0)
        chips.setSpacing(5)
        chip_labels = assignments if assignments else ["未设为默认"]
        for label in chip_labels:
            chip = QLabel(label)
            chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
            chip.setStyleSheet(
                f"background:{c['chip_bg']}; color:{c['chip_fg']};"
                f"border:1px solid {c['chip_border']};"
                "border-radius:7px; padding:1px 7px; font-size:10.5px;"
            )
            chips.addWidget(chip)
        chips.addStretch(1)
        layout.addLayout(chips)
        return row

    def _compact_provider_text(self, text: str, limit: int) -> str:
        value = " ".join((text or "").split())
        if len(value) <= limit:
            return value
        return value[: max(0, limit - 3)] + "..."

    def _refresh_provider_combos(self) -> None:
        combo = self.default_combo
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("未设置", userData="")
        for p in self._settings.providers:
            name = p.get("name") or p.get("id") or "未命名模型"
            model = p.get("model") or "未指定模型"
            combo.addItem(f"{name} ({model})", userData=p.get("id") or "")
        idx = combo.findData(self._settings.selected_provider_id or "")
        combo.setCurrentIndex(max(idx, 0))
        combo.blockSignals(False)

    def _on_assignment_changed(self, *_args) -> None:
        self._sync_combo_values_from_ui()
        self._refresh_provider_list()

    def _selected_combo_value(self, combo: ComboBox) -> str | None:
        value = combo.currentData()
        return value if isinstance(value, str) and value else None

    def _find_provider(self, provider_id: str | None) -> dict[str, Any] | None:
        if not provider_id:
            return None
        return next((p for p in self._settings.providers if p.get("id") == provider_id), None)

    def _selected_provider_id(self) -> str | None:
        item = self.provider_list.currentItem()
        if item is None:
            return None
        value = item.data(Qt.ItemDataRole.UserRole)
        return value if isinstance(value, str) and value else None

    def _on_provider_double_clicked(self, item: QListWidgetItem) -> None:
        if item is not None:
            self.provider_list.setCurrentItem(item)
        self._open_edit_provider_dialog()

    def _open_new_provider_dialog(self) -> None:
        dlg = ProviderEditDialog(self, provider=None)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        provider = dlg.result_provider()
        if not provider:
            return
        self._settings.providers.append(provider)
        if not self._settings.selected_provider_id:
            self._settings.selected_provider_id = provider.get("id")
        self._after_providers_changed(select_id=provider.get("id"))
        name = provider.get("name") or "未命名模型"
        self.status_label.setText(f"已添加「{name}」，点「保存」写入磁盘。")
        InfoBar.success(
            "已添加模型",
            f"「{name}」已加入列表，记得点底部「保存」落盘。",
            parent=self,
            position=InfoBarPosition.TOP,
            duration=3500,
        )

    def _open_edit_provider_dialog(self) -> None:
        provider_id = self._selected_provider_id()
        provider = self._find_provider(provider_id)
        if provider is None:
            InfoBar.warning(
                "请先选择模型",
                "在左侧列表点选一项，或点「添加模型…」。",
                parent=self,
                position=InfoBarPosition.TOP,
                duration=3000,
            )
            return
        dlg = ProviderEditDialog(self, provider=provider)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        updated = dlg.result_provider()
        if not updated:
            return
        pid = updated.get("id")
        for i, p in enumerate(self._settings.providers):
            if p.get("id") == pid:
                self._settings.providers[i] = updated
                break
        self._after_providers_changed(select_id=pid)
        name = updated.get("name") or "未命名模型"
        self.status_label.setText(f"已更新「{name}」，点「保存」写入磁盘。")
        InfoBar.success(
            "已更新模型",
            f"「{name}」已更新，记得点「保存」。",
            parent=self,
            position=InfoBarPosition.TOP,
            duration=3000,
        )

    def _after_providers_changed(self, *, select_id: str | None = None) -> None:
        self._sync_combo_values_from_ui()
        self._refresh_provider_list(select_id=select_id)
        self._refresh_provider_combos()
        self._refresh_vision_provider_combo()
        self._refresh_speech_provider_combo()

    def _delete_selected(self) -> None:
        item = self.provider_list.currentItem()
        if item is None:
            InfoBar.warning(
                "未选择",
                "请先在列表中选择要删除的模型。",
                parent=self,
                position=InfoBarPosition.TOP,
                duration=2500,
            )
            return
        provider_id = item.data(Qt.ItemDataRole.UserRole)
        provider = self._find_provider(provider_id)
        if provider is None:
            return
        name = provider.get("name") or provider_id
        answer = QMessageBox.question(self, "删除模型", f"确定删除 {name} 吗？")
        if answer != QMessageBox.StandardButton.Yes:
            return

        self._settings.providers = [
            p for p in self._settings.providers if p.get("id") != provider_id
        ]
        if self._settings.selected_provider_id == provider_id:
            self._settings.selected_provider_id = None
        self._settings.work_provider_id = None
        self._settings.companion_provider_id = None
        self._after_providers_changed(select_id=None)
        self.status_label.setText("已删除，点击保存写入配置。")
        InfoBar.success(
            "已删除",
            f"「{name}」已从列表移除，记得点「保存」。",
            parent=self,
            position=InfoBarPosition.TOP,
            duration=3000,
        )

    def _sync_combo_values_from_ui(self) -> None:
        self._settings.selected_provider_id = self._selected_combo_value(self.default_combo)
        self._settings.work_provider_id = None
        self._settings.companion_provider_id = None

    def _save(self) -> None:
        self._sync_combo_values_from_ui()
        new_vision = self._collect_vision_from_ui()
        new_speech = self._collect_speech_from_ui()
        vision_changed = new_vision != {
            k: self._vision.get(k) for k in new_vision
        }
        try:
            self._settings.app_config["speechInputEnabled"] = new_speech["enabled"]
            self._settings.app_config["speechAlwaysListeningEnabled"] = new_speech[
                "always_listening"
            ]
            self._settings.app_config["speechWakeWords"] = new_speech["wake_words"]
            self._settings.app_config["speechWakeWordRequired"] = new_speech[
                "wake_required"
            ]
            self._settings.app_config["speechBackend"] = new_speech["backend"]
            self._settings.app_config["speechProviderId"] = new_speech["provider_id"]
            self._settings.app_config["speechModel"] = new_speech["model"]
            self._settings.app_config["speechLanguage"] = new_speech["language"]
            save_provider_settings(self._settings)
            save_vision_settings(new_vision)
        except OSError as e:
            QMessageBox.critical(self, "保存失败", str(e))
            return
        self._vision.update(new_vision)
        self._speech.update(new_speech)
        if vision_changed:
            # 通知外层重启 vision_watcher，让开关/间隔/模型改动立即生效。
            self.vision_settings_changed.emit()
        self.status_label.setText("已保存。")
        InfoBar.success(
            "已保存",
            "模型设置已写入。",
            parent=self,
            position=InfoBarPosition.TOP,
            duration=2000,
        )
