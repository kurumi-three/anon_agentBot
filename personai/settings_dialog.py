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

from PySide6.QtCore import Qt, QObject, QSize, Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QFormLayout,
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
    CheckBox,
    ComboBox,
    DoubleSpinBox,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    ListWidget,
    PasswordLineEdit,
    PrimaryPushButton,
    PushButton,
    SettingCard,
    SettingCardGroup,
    SpinBox,
    SubtitleLabel,
    SwitchSettingCard,
)
from qfluentwidgets import FluentIcon as FIF

from .provider_client import ModelConfig, test_connection
from .settings_store import (
    load_provider_settings,
    load_vision_settings,
    new_provider_id,
    normalize_base_url,
    save_app_config,
    save_provider_settings,
    save_vision_settings,
)

PROVIDER_TYPES = (
    ("openai-compatible", "OpenAI compatible"),
    ("ollama", "Ollama"),
    ("lm-studio", "LM Studio"),
)

PROVIDER_ITEM_HEIGHT = 76


class _TestSignals(QObject):
    """把后台测试线程的结果 marshal 回主线程。"""

    done = Signal(bool, str)


class ModelSettingsPage(QWidget):
    """模型 Provider 配置页（设置中心子页面）。"""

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
        self._editing_id: str | None = None
        self._test_signals = _TestSignals()
        self._test_signals.done.connect(self._on_test_done)
        self._build_ui()
        self._refresh_provider_list()
        self._refresh_provider_combos()
        self._refresh_vision_section()
        self._refresh_speech_section()
        self._clear_form()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        content = QHBoxLayout()
        content.setSpacing(16)

        # —— 左：已配置的模型列表 ——
        left = QVBoxLayout()
        left.setSpacing(8)
        left.addWidget(SubtitleLabel("已配置的模型"))

        self.provider_list = ListWidget()
        self.provider_list.currentItemChanged.connect(self._on_selected_provider)
        self.provider_list.setStyleSheet(
            "QListWidget{background:transparent; border:none; outline:none;}"
            "QListWidget::item{border-radius:8px; margin:2px 0; padding:0;}"
            "QListWidget::item:selected{background:rgba(0,150,170,24);}"
            "QListWidget::item:hover{background:rgba(0,0,0,10);}"
        )
        left.addWidget(self.provider_list, 1)

        list_buttons = QHBoxLayout()
        self.new_btn = PushButton("新建")
        self.new_btn.clicked.connect(self._start_new_provider)
        self.delete_btn = PushButton("删除")
        self.delete_btn.clicked.connect(self._delete_selected)
        list_buttons.addWidget(self.new_btn)
        list_buttons.addWidget(self.delete_btn)
        left.addLayout(list_buttons)

        content.addLayout(left, 1)

        # —— 右：模型分配 + 屏幕感知 + 模型详情 ——
        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        right_scroll.setStyleSheet(
            "QScrollArea{background:transparent; border:none;}"
            "QScrollBar:vertical{background:transparent;width:8px;}"
            "QScrollBar::handle:vertical{background:rgba(90,90,102,140);border-radius:4px;}"
        )
        right_host = QWidget()
        right_host.setStyleSheet("background:transparent;")
        right = QVBoxLayout(right_host)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(12)

        # 模型分配：统一默认模型。
        assign = SettingCardGroup("模型分配", right_host)
        self.default_combo = ComboBox()
        card = SettingCard(FIF.ROBOT, "默认模型", "聊天、任务画布和帮手协作都会优先使用它")
        self.default_combo.setMinimumWidth(240)
        card.hBoxLayout.addWidget(self.default_combo)
        card.hBoxLayout.addSpacing(16)
        assign.addSettingCard(card)
        right.addWidget(assign)
        self.default_combo.currentIndexChanged.connect(self._on_assignment_changed)

        # 屏幕感知
        self._build_vision_section(right)

        # 麦克风语音输入
        self._build_speech_section(right)

        # 桌宠形象（主桌宠 Live2D）
        self._build_avatar_section(right)

        # 模型详情表单
        detail_head = QHBoxLayout()
        detail_head.addWidget(SubtitleLabel("模型详情"))
        self.provider_status = CaptionLabel("")
        self.provider_status.setMinimumWidth(72)
        self.provider_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        detail_head.addWidget(self.provider_status)
        detail_head.addStretch(1)
        right.addLayout(detail_head)

        self.provider_summary = CaptionLabel("")
        self.provider_summary.setWordWrap(True)
        self.provider_summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        right.addWidget(self.provider_summary)

        editor_host = QWidget()
        editor_host.setObjectName("modelEditor")
        editor_host.setStyleSheet(
            "QWidget#modelEditor{"
            "border:1px solid rgba(128,128,128,80);"
            "border-radius:10px;"
            "background-color:rgba(128,128,128,14);"
            "}"
        )
        editor = QVBoxLayout(editor_host)
        editor.setContentsMargins(14, 12, 14, 12)
        editor.setSpacing(10)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)
        self.name_input = LineEdit()
        self.name_input.setPlaceholderText("例如：本地 LM Studio")
        self.type_combo = ComboBox()
        for value, label in PROVIDER_TYPES:
            self.type_combo.addItem(label, userData=value)
        self.base_url_input = LineEdit()
        self.base_url_input.setPlaceholderText("例如：http://localhost:1234")
        self.api_key_input = PasswordLineEdit()
        self.api_key_input.setPlaceholderText("云端服务填写 API Key，本地端点可留空")
        self.model_input = LineEdit()
        self.model_input.setPlaceholderText("例如：gpt-4o-mini")
        self.temperature_input = DoubleSpinBox()
        self.temperature_input.setRange(0.0, 2.0)
        self.temperature_input.setSingleStep(0.1)
        self.temperature_input.setDecimals(2)
        self.enabled_input = CheckBox("启用")
        self.enabled_input.setChecked(True)
        self.name_input.textChanged.connect(lambda _text: self._refresh_form_summary_from_inputs())
        self.base_url_input.textChanged.connect(lambda _text: self._refresh_form_summary_from_inputs())
        self.model_input.textChanged.connect(lambda _text: self._refresh_form_summary_from_inputs())
        self.type_combo.currentIndexChanged.connect(lambda _idx: self._refresh_form_summary_from_inputs())
        self.type_combo.currentIndexChanged.connect(lambda _idx: self._on_provider_type_changed())
        self.enabled_input.stateChanged.connect(lambda _state: self._refresh_form_summary_from_inputs())

        form.addRow(BodyLabel("名称"), self.name_input)
        form.addRow(BodyLabel("协议类型"), self.type_combo)
        form.addRow(BodyLabel("Base URL"), self.base_url_input)
        form.addRow(BodyLabel("API Key"), self.api_key_input)
        form.addRow(BodyLabel("模型"), self.model_input)
        form.addRow(BodyLabel("温度"), self.temperature_input)
        form.addRow(BodyLabel(""), self.enabled_input)
        editor.addLayout(form)

        form_buttons = QHBoxLayout()
        self.test_btn = PushButton("测试连接")
        self.test_btn.clicked.connect(self._test_connection)
        self.add_update_btn = PushButton("添加")
        self.add_update_btn.clicked.connect(self._add_or_update_provider)
        form_buttons.addStretch(1)
        form_buttons.addWidget(self.test_btn)
        form_buttons.addWidget(self.add_update_btn)
        editor.addLayout(form_buttons)
        right.addWidget(editor_host)

        hint = CaptionLabel(
            "点左侧「新建」清空表单录入新模型；填完可点「添加」加入列表，"
            "或直接点底部「保存」写入磁盘（会自动补全 Base URL 的 /v1）。"
            "「添加」适合一次录入多个模型再统一保存。"
        )
        hint.setWordWrap(True)
        right.addWidget(hint)
        right.addStretch(1)

        right_scroll.setWidget(right_host)
        content.addWidget(right_scroll, 2)
        root.addLayout(content, 1)

        bottom_host = QWidget()
        bottom_host.setObjectName("modelSettingsBottomBar")
        bottom_host.setStyleSheet(
            "QWidget#modelSettingsBottomBar{"
            "background:rgba(255,255,255,190);"
            "border:1px solid rgba(128,128,128,55);"
            "border-radius:10px;"
            "}"
        )
        bottom = QHBoxLayout(bottom_host)
        bottom.setContentsMargins(12, 8, 12, 8)
        self.status_label = BodyLabel("")
        save_btn = PrimaryPushButton("保存")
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
        colors = {
            "good": ("#dff6dd", "#107c10", "#9fd89f"),
            "warning": ("#fff4ce", "#8a5a00", "#f3d26a"),
            "danger": ("#fde7e9", "#a4262c", "#f1a7ad"),
            "muted": ("#f3f3f3", "#616161", "#d0d0d0"),
        }
        bg, fg, border = colors.get(tone, colors["muted"])
        self.avatar_status.setText(text)
        self.avatar_status.setStyleSheet(
            f"background-color:{bg}; color:{fg}; border:1px solid {border};"
            "border-radius:11px; padding:2px 9px; font-size:11px; font-weight:bold;"
        )

    def _set_provider_status(self, text: str, tone: str) -> None:
        colors = {
            "good": ("#dff6dd", "#107c10", "#9fd89f"),
            "muted": ("#f3f3f3", "#616161", "#d0d0d0"),
            "warning": ("#fff4ce", "#8a5a00", "#f3d26a"),
        }
        bg, fg, border = colors.get(tone, colors["muted"])
        self.provider_status.setText(text)
        self.provider_status.setStyleSheet(
            f"background-color:{bg}; color:{fg}; border:1px solid {border};"
            "border-radius:11px; padding:2px 9px; font-size:11px; font-weight:bold;"
        )

    def _refresh_provider_summary(self, provider: dict[str, Any] | None = None) -> None:
        if provider is None:
            self._set_provider_status("新建", "warning")
            self.provider_summary.setText("正在编辑一个新的模型配置。填写 Base URL 和模型后可先测试连接，再添加到列表。")
            return
        name = provider.get("name") or provider.get("id") or "未命名模型"
        model = provider.get("model") or "未指定模型"
        base_url = provider.get("baseUrl") or "未填写 Base URL"
        enabled = bool(provider.get("enabled", True))
        self._set_provider_status("启用" if enabled else "停用", "good" if enabled else "muted")
        self.provider_summary.setText(f"{name} · {model}\n{base_url}")

    def _refresh_form_summary_from_inputs(self) -> None:
        if not hasattr(self, "provider_summary"):
            return
        name = self.name_input.text().strip() or "未命名模型"
        model = self.model_input.text().strip() or "未指定模型"
        protocol = self._provider_type_label(self.type_combo.currentData())
        base_url = normalize_base_url(self.base_url_input.text()) or "未填写 Base URL"
        is_enabled = self.enabled_input.isChecked()
        if self._editing_id:
            self._set_provider_status("启用" if is_enabled else "停用", "good" if is_enabled else "muted")
        else:
            self._set_provider_status("新建", "warning")
        self.provider_summary.setText(f"{name} · {model} · {protocol}\n{base_url}")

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

    def _refresh_provider_list(self) -> None:
        selected_id = self._editing_id
        self.provider_list.blockSignals(True)
        self.provider_list.clear()
        current_row = -1
        for idx, p in enumerate(self._settings.providers):
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, p.get("id"))
            item.setSizeHint(QSize(0, PROVIDER_ITEM_HEIGHT))
            self.provider_list.addItem(item)
            self.provider_list.setItemWidget(item, self._provider_list_widget(p))
            if p.get("id") == selected_id:
                current_row = idx
        if current_row >= 0:
            self.provider_list.setCurrentRow(current_row)
        self.provider_list.blockSignals(False)

    def _provider_type_label(self, provider_type: str | None) -> str:
        for value, label in PROVIDER_TYPES:
            if value == provider_type:
                return label
        return provider_type or "OpenAI compatible"

    def _on_provider_type_changed(self) -> None:
        provider_type = self.type_combo.currentData()
        current_base = self.base_url_input.text().strip()
        known_local_defaults = {"http://localhost:11434", "http://localhost:1234"}
        if provider_type == "ollama":
            if not current_base or current_base in known_local_defaults:
                self.base_url_input.setText("http://localhost:11434")
            if not self.model_input.text().strip():
                self.model_input.setPlaceholderText("例如：qwen2.5:7b / llama3.1:8b")
        elif provider_type == "lm-studio":
            if not current_base or current_base in known_local_defaults:
                self.base_url_input.setText("http://localhost:1234")
            if not self.model_input.text().strip():
                self.model_input.setPlaceholderText("例如：local-model")
        else:
            self.model_input.setPlaceholderText("例如：gpt-4o-mini")
        self._refresh_form_summary_from_inputs()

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

        row = QWidget()
        row.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.setStyleSheet("background:transparent;")
        layout = QVBoxLayout(row)
        layout.setContentsMargins(10, 7, 10, 7)
        layout.setSpacing(4)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        name_label = QLabel(self._compact_provider_text(name, 18))
        name_label.setToolTip(name)
        name_label.setStyleSheet("font-size:13px; font-weight:600; color:#111827;")
        top.addWidget(name_label, 1)
        state_label = QLabel("启用" if enabled else "停用")
        state_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        state_label.setStyleSheet(
            "background:#dff6dd; color:#107c10; border:1px solid #9fd89f;"
            "border-radius:8px; padding:1px 7px; font-size:10.5px; font-weight:600;"
            if enabled
            else "background:#f3f3f3; color:#616161; border:1px solid #d0d0d0;"
            "border-radius:8px; padding:1px 7px; font-size:10.5px; font-weight:600;"
        )
        top.addWidget(state_label)
        layout.addLayout(top)

        model_label = QLabel(self._compact_provider_text(f"{model} · {protocol}", 30))
        model_label.setToolTip(f"{model} · {protocol}")
        model_label.setStyleSheet("font-size:11px; color:#5f6673;")
        layout.addWidget(model_label)

        chips = QHBoxLayout()
        chips.setContentsMargins(0, 0, 0, 0)
        chips.setSpacing(4)
        chip_labels = assignments if assignments else ["未分配"]
        for label in chip_labels:
            chip = QLabel(label)
            chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
            chip.setStyleSheet(
                "background:#eef2f7; color:#475569; border:1px solid #d7dde7;"
                "border-radius:7px; padding:1px 6px; font-size:10px;"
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

    def _on_selected_provider(self, current: QListWidgetItem | None, _previous) -> None:
        if current is None:
            return
        provider_id = current.data(Qt.ItemDataRole.UserRole)
        provider = self._find_provider(provider_id)
        if provider is None:
            return
        self._editing_id = provider.get("id")
        self.name_input.setText(provider.get("name", ""))
        type_idx = self.type_combo.findData(provider.get("type", "openai-compatible"))
        self.type_combo.setCurrentIndex(max(type_idx, 0))
        self.base_url_input.setText(provider.get("baseUrl", ""))
        self.api_key_input.setText(provider.get("apiKey", ""))
        self.model_input.setText(provider.get("model", ""))
        self.temperature_input.setValue(float(provider.get("temperature", 0.7)))
        self.enabled_input.setChecked(bool(provider.get("enabled", True)))
        self.add_update_btn.setText("更新")
        self._refresh_provider_summary(provider)
        self.status_label.clear()

    def _find_provider(self, provider_id: str | None) -> dict[str, Any] | None:
        if not provider_id:
            return None
        return next((p for p in self._settings.providers if p.get("id") == provider_id), None)

    def _clear_form(self) -> None:
        self._editing_id = None
        self.provider_list.clearSelection()
        self.name_input.clear()
        self.type_combo.setCurrentIndex(0)
        self.base_url_input.clear()
        self.api_key_input.clear()
        self.model_input.clear()
        self.temperature_input.setValue(0.7)
        self.enabled_input.setChecked(True)
        self.add_update_btn.setText("添加")
        self._refresh_provider_summary(None)
        self.status_label.clear()

    def _start_new_provider(self) -> None:
        """左侧「新建」：清空表单并给明确反馈，聚焦名称框方便立刻输入。"""
        self._clear_form()
        self.name_input.setFocus()
        self.status_label.setText("新建模型：请填写右侧表单，完成后点「添加」或「保存」。")
        InfoBar.info(
            "新建模型",
            "已清空表单，请在右侧填写 Base URL 与模型名。",
            parent=self,
            position=InfoBarPosition.TOP,
            duration=3500,
        )

    def _test_connection(self) -> None:
        """用当前表单里的配置（无需先保存）发一个最小请求验证能否连上。"""
        base_url = normalize_base_url(self.base_url_input.text())
        model = self.model_input.text().strip()
        if not base_url or not model:
            QMessageBox.warning(self, "缺少信息", "请先填写 Base URL 和模型再测试。")
            return
        cfg = ModelConfig(
            base_url=base_url,
            api_key=self.api_key_input.text().strip(),
            model=model,
            temperature=self.temperature_input.value(),
        )
        self.test_btn.setEnabled(False)
        self.test_btn.setText("测试中…")
        self.status_label.setText("正在连接…")

        def work() -> None:
            ok, msg = test_connection(cfg)
            self._test_signals.done.emit(ok, msg)

        threading.Thread(target=work, daemon=True).start()

    def _on_test_done(self, ok: bool, msg: str) -> None:
        self.test_btn.setEnabled(True)
        self.test_btn.setText("测试连接")
        self.status_label.setText(("✓ " if ok else "✗ ") + msg)
        if ok:
            InfoBar.success("连接成功", msg, parent=self, position=InfoBarPosition.TOP, duration=3000)
        else:
            InfoBar.error("连接失败", msg, parent=self, position=InfoBarPosition.TOP, duration=4000)

    def _form_is_empty(self) -> bool:
        """表单是否什么都没填（用于判断「保存」时要不要顺带提交表单）。"""
        return not (
            self.base_url_input.text().strip()
            or self.model_input.text().strip()
            or self.name_input.text().strip()
        )

    def _commit_form(self, *, warn: bool = True) -> bool:
        """把当前右侧表单提交进 providers 列表（内存）。成功返回 True。

        Base URL / 模型必填；缺失时按 warn 决定是否弹提示。
        """
        name = self.name_input.text().strip() or "未命名模型"
        base_url = normalize_base_url(self.base_url_input.text())
        model = self.model_input.text().strip()
        if not base_url or not model:
            if warn:
                QMessageBox.warning(self, "缺少信息", "请填写 Base URL 和模型。")
            return False

        provider_id = self._editing_id or new_provider_id()
        provider = {
            "id": provider_id,
            "name": name,
            "type": self.type_combo.currentData(),
            "baseUrl": base_url,
            "apiKey": self.api_key_input.text().strip(),
            "model": model,
            "temperature": self.temperature_input.value(),
            "enabled": self.enabled_input.isChecked(),
        }

        idx = next(
            (i for i, p in enumerate(self._settings.providers) if p.get("id") == provider_id),
            -1,
        )
        if idx >= 0:
            self._settings.providers[idx] = provider
        else:
            self._settings.providers.append(provider)
            if not self._settings.selected_provider_id:
                self._settings.selected_provider_id = provider_id

        self._editing_id = provider_id
        self._sync_combo_values_from_ui()
        self._refresh_provider_list()
        self._refresh_provider_combos()
        self._refresh_vision_provider_combo()
        self._refresh_speech_provider_combo()
        self._refresh_provider_summary(provider)
        return True

    def _add_or_update_provider(self) -> None:
        creating = self._editing_id is None
        if not self._commit_form():
            return
        name = self.name_input.text().strip() or "未命名模型"
        if creating:
            self.status_label.setText(f"已添加「{name}」，点「保存」写入磁盘。")
            InfoBar.success(
                "已加入列表",
                f"「{name}」已添加，记得点底部「保存」落盘。",
                parent=self,
                position=InfoBarPosition.TOP,
                duration=3500,
            )
            # 继续方便录入下一个：清空为新建态但保留成功提示
            self._editing_id = None
            self.provider_list.clearSelection()
            self.name_input.clear()
            self.base_url_input.clear()
            self.api_key_input.clear()
            self.model_input.clear()
            self.temperature_input.setValue(0.7)
            self.enabled_input.setChecked(True)
            self.add_update_btn.setText("添加")
            self._refresh_provider_summary(None)
            self.name_input.setFocus()
        else:
            self.status_label.setText(f"已更新「{name}」，点「保存」写入磁盘。")
            InfoBar.success(
                "已更新",
                f"「{name}」已更新，记得点「保存」。",
                parent=self,
                position=InfoBarPosition.TOP,
                duration=3000,
            )

    def _delete_selected(self) -> None:
        item = self.provider_list.currentItem()
        if item is None:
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
        self._refresh_provider_list()
        self._refresh_provider_combos()
        self._refresh_vision_provider_combo()
        self._refresh_speech_provider_combo()
        self._clear_form()
        self.status_label.setText("已删除，点击保存写入配置。")

    def _sync_combo_values_from_ui(self) -> None:
        self._settings.selected_provider_id = self._selected_combo_value(self.default_combo)
        self._settings.work_provider_id = None
        self._settings.companion_provider_id = None

    def _save(self) -> None:
        # 「保存」直接成事：若右侧表单填了内容（且尚未加入列表），先提交进列表，
        # 不必让用户先点「添加/更新」。表单留空则只保存现有列表（纯改默认/删除等）。
        if not self._form_is_empty():
            if not self._commit_form(warn=True):
                return  # 填了但缺 Base URL/模型 → 已弹提示，别静默写盘丢内容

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
        # 保存后若正在编辑，按钮文案保持「更新」；否则回到「添加」
        if self._editing_id is None:
            self.add_update_btn.setText("添加")
        else:
            self.add_update_btn.setText("更新")
