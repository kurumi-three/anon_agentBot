"""模型设置页（PySide6 + qfluentwidgets）。

原为独立 QDialog，现改造成「设置中心」FluentWindow 的一个子页面（QWidget）。
只换外观（Fluent 控件 + SettingCard），持久化与业务逻辑保持不变；
`.personai/*.json` 读写格式不变（语言无关接口，与 sidecar 解耦）。
"""
from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QSize, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidgetItem,
    QMessageBox,
    QScrollArea,
    QSizePolicy,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    DoubleSpinBox,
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
    ToolButton,
)
from qfluentwidgets import FluentIcon as FIF

# 语音端点检测默认值,与 speech_input.DEFAULT_* 一致。
# 不直接 import speech_input:设置页无须拉起 QtMultimedia/numpy。
_SPEECH_SILENCE_DEFAULT = 1.6
_SPEECH_MERGE_DEFAULT = 0.9
_SPEECH_THRESHOLD_DEFAULT = 0.018
_SPEECH_KWS_THRESHOLD_DEFAULT = 0.55


def _cfg_float(value: object, fallback: float) -> float:
    """配置值转 float;缺失/类型不对回退默认。"""
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return float(fallback)

from .provider_edit_dialog import PROVIDER_TYPES, ProviderEditDialog
from .config import load_app_config
from .usage_values import normalize_pricing
from .settings_store import (
    load_provider_settings,
    load_vision_settings,
    save_app_config,
    save_provider_settings,
    save_vision_settings,
)
from . import settings_ui as sui
from .tts_engines import (
    DEFAULT_EDGE_RATE,
    DEFAULT_EDGE_VOICE,
    DEFAULT_GPT_SOVITS_SPEED,
    DEFAULT_GPT_SOVITS_URL,
    classify_tts_failure,
    probe_tts_service,
    tts_engine_id,
    validate_tts_config,
)

PROVIDER_ITEM_HEIGHT = 82
DEFAULT_TTS_PREVIEW_TEXT = "你好，我已经准备好了，接下来要处理什么？"


class ModelSettingsPage(QWidget):
    """模型 Provider 配置页（设置中心子页面）。

    列表 / 分配 / 语音与感知在此页；添加与编辑模型走独立对话框 ProviderEditDialog。
    """

    # 保存时若屏幕感知配置有改动则 emit，外层据此重启 vision_watcher 让其立即生效。
    vision_settings_changed = Signal()
    tts_preview_requested = Signal(str, str, object)
    tts_preview_cancel_requested = Signal(str)
    _tts_status_checked = Signal(str, str, str)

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
            "silence_seconds": _cfg_float(
                app_cfg.get("speechSilenceSeconds"), _SPEECH_SILENCE_DEFAULT
            ),
            "merge_window_seconds": _cfg_float(
                app_cfg.get("speechMergeWindowSeconds"), _SPEECH_MERGE_DEFAULT
            ),
            "silence_threshold": _cfg_float(
                app_cfg.get("speechSilenceThreshold"), _SPEECH_THRESHOLD_DEFAULT
            ),
            "kws_threshold": _cfg_float(
                app_cfg.get("speechKwsThreshold"), _SPEECH_KWS_THRESHOLD_DEFAULT
            ),
            "adaptive_vad": bool(app_cfg.get("speechAdaptiveVad", True)),
            "provider_id": app_cfg.get("speechProviderId"),
            "model": app_cfg.get("speechModel") or "whisper-1",
            "language": app_cfg.get("speechLanguage") or "zh",
        }
        self._tts = {
            "voiceEnabled": bool(app_cfg.get("voiceEnabled", True)),
            "ttsEngine": app_cfg.get("ttsEngine") or "edge",
            "voiceName": app_cfg.get("voiceName") or DEFAULT_EDGE_VOICE,
            "voiceRate": app_cfg.get("voiceRate") or DEFAULT_EDGE_RATE,
            "ttsGptSovitsBaseUrl": (
                app_cfg.get("ttsGptSovitsBaseUrl") or DEFAULT_GPT_SOVITS_URL
            ),
            "ttsGptSovitsReferenceAudio": (
                app_cfg.get("ttsGptSovitsReferenceAudio") or ""
            ),
            "ttsGptSovitsReferenceText": (
                app_cfg.get("ttsGptSovitsReferenceText") or ""
            ),
            "ttsGptSovitsSpeed": app_cfg.get(
                "ttsGptSovitsSpeed",
                DEFAULT_GPT_SOVITS_SPEED,
            ),
            "ttsGptSovitsTextLanguage": (
                app_cfg.get("ttsGptSovitsTextLanguage") or "zh"
            ),
            "ttsGptSovitsPromptLanguage": (
                app_cfg.get("ttsGptSovitsPromptLanguage") or "zh"
            ),
            "ttsGptSovitsTimeoutSeconds": app_cfg.get(
                "ttsGptSovitsTimeoutSeconds",
                60,
            ),
        }
        self._tts_status_request_id = ""
        self._tts_preview_request_id = ""
        self._tts_status_checked.connect(self._on_tts_status_checked)
        self._build_ui()
        self._refresh_provider_list()
        self._refresh_provider_combos()
        self._refresh_vision_section()
        self._refresh_speech_section()
        self._refresh_tts_section()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(*sui.page_margins())
        root.setSpacing(sui.page_spacing())

        self.sections = QTabWidget()
        self.sections.setObjectName("modelSettingsSections")
        self.sections.setDocumentMode(True)
        self.sections.setStyleSheet(
            "QTabWidget::pane{border:0;background:transparent;}"
            "QTabBar::tab{padding:12px 18px;border:0;border-bottom:2px solid transparent;}"
            "QTabBar::tab:selected{border-bottom:2px solid palette(highlight);font-weight:600;}"
        )
        root.addWidget(self.sections, 1)
        models_host = QWidget()
        models_layout = QVBoxLayout(models_host)
        models_layout.setContentsMargins(0, 14, 0, 0)
        models_layout.setSpacing(14)
        self.sections.addTab(models_host, "模型服务")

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

        assign = SettingCardGroup("默认模型", models_host)
        self.default_combo = ComboBox()
        card = SettingCard(
            FIF.ROBOT, "当前使用的模型", "桌宠聊天与任务执行默认使用这个模型"
        )
        self.default_combo.setMinimumWidth(260)
        card.hBoxLayout.addWidget(self.default_combo)
        card.hBoxLayout.addSpacing(12)
        assign.addSettingCard(card)
        models_layout.addWidget(assign)
        models_layout.addWidget(left_panel, 1)
        self.default_combo.currentIndexChanged.connect(self._on_assignment_changed)

        for title, build in (
            ("屏幕感知", self._build_vision_section),
            ("语音输入", self._build_speech_section),
            ("语音输出", self._build_tts_section),
            ("桌宠形象", self._build_avatar_section),
        ):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            host = QWidget()
            layout = QVBoxLayout(host)
            layout.setContentsMargins(0, 14, 4, 0)
            layout.setSpacing(14)
            build(layout)
            layout.addStretch(1)
            scroll.setWidget(host)
            self.sections.addTab(scroll, title)

        # Long help text must wrap beside inputs, including at 125%/150% DPI.
        for setting in self.findChildren(SettingCard):
            setting.contentLabel.setWordWrap(True)
            setting.contentLabel.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            setting.vBoxLayout.setAlignment(setting.contentLabel, Qt.AlignmentFlag(0))
            setting.hBoxLayout.setStretch(2, 1)
            setting.hBoxLayout.setStretch(4, 0)
            setting.setFixedHeight(104)

        bottom_host = QWidget()
        bottom_host.setObjectName("modelSettingsBottomBar")
        bottom_host.setStyleSheet(sui.bottom_bar_qss("modelSettingsBottomBar"))
        bottom = QHBoxLayout(bottom_host)
        bottom.setContentsMargins(14, 10, 14, 10)
        bottom.setSpacing(12)
        self.status_label = CaptionLabel("切换分类会保留修改；完成后保存设置。")
        self.status_label.setWordWrap(True)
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
            "开启后后台定时截图；画面变化时发送给配置的视觉模型，或使用本地 OCR。可在托盘关闭",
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
            FIF.PHOTO, "使用模型", "截图会发给该模型服务商；此循环本地仅保存文字摘要，不逐帧保存原图"
        )
        self.vision_provider_combo = ComboBox()
        self.vision_provider_combo.setMinimumWidth(240)
        self.vision_provider_card.hBoxLayout.addWidget(self.vision_provider_combo)
        self.vision_provider_card.hBoxLayout.addSpacing(16)

        group.addSettingCard(self.vision_switch_card)
        group.addSettingCard(self.vision_interval_card)
        group.addSettingCard(self.vision_provider_card)
        self.vision_ocr_card = SwitchSettingCard(
            FIF.PHOTO, "允许后台本地 OCR 降级",
            "默认关闭；视觉模型不可用时加载本地 RapidOCR，会增加一些内存与 CPU 占用",
        )
        group.addSettingCard(self.vision_ocr_card)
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
        silence_card = SettingCard(
            FIF.STOP_WATCH,
            "停顿判定时长",
            "说完停顿多久算一句结束。说话爱想词、爱换气就调大，1.6~2.5 秒较稳",
        )
        self.speech_silence_input = DoubleSpinBox()
        self.speech_silence_input.setRange(0.4, 5.0)
        self.speech_silence_input.setSingleStep(0.1)
        self.speech_silence_input.setDecimals(1)
        self.speech_silence_input.setSuffix(" 秒")
        self.speech_silence_input.setMinimumWidth(140)
        silence_card.hBoxLayout.addWidget(self.speech_silence_input)
        silence_card.hBoxLayout.addSpacing(16)

        merge_card = SettingCard(
            FIF.EDIT,
            "续说合并窗口",
            "识别完再等一会儿；期间接着说会拼成同一句发出。0 = 关闭，识别完立即发送",
        )
        self.speech_merge_input = DoubleSpinBox()
        self.speech_merge_input.setRange(0.0, 5.0)
        self.speech_merge_input.setSingleStep(0.1)
        self.speech_merge_input.setDecimals(1)
        self.speech_merge_input.setSuffix(" 秒")
        self.speech_merge_input.setMinimumWidth(140)
        merge_card.hBoxLayout.addWidget(self.speech_merge_input)
        merge_card.hBoxLayout.addSpacing(16)

        threshold_card = SettingCard(
            FIF.VOLUME,
            "人声音量门限",
            "低于此音量算环境噪声。误触发多就调大，说话总识别不到就调小",
        )
        self.speech_threshold_input = DoubleSpinBox()
        self.speech_threshold_input.setRange(0.001, 0.200)
        self.speech_threshold_input.setSingleStep(0.002)
        self.speech_threshold_input.setDecimals(3)
        self.speech_threshold_input.setMinimumWidth(140)
        threshold_card.hBoxLayout.addWidget(self.speech_threshold_input)
        threshold_card.hBoxLayout.addSpacing(16)

        kws_card = SettingCard(
            FIF.MICROPHONE,
            "声学唤醒门槛",
            "越高越不容易被环境音/近音误唤醒。误触多就调大，叫了没反应就调小，建议 0.45~0.65",
        )
        self.speech_kws_input = DoubleSpinBox()
        self.speech_kws_input.setRange(0.10, 0.80)
        self.speech_kws_input.setSingleStep(0.05)
        self.speech_kws_input.setDecimals(2)
        self.speech_kws_input.setMinimumWidth(140)
        kws_card.hBoxLayout.addWidget(self.speech_kws_input)
        kws_card.hBoxLayout.addSpacing(16)

        self.speech_adaptive_vad_card = SwitchSettingCard(
            FIF.VOLUME,
            "自动适应环境噪声",
            "按实测底噪自动抬高门限，并对句尾轻声放宽，避免半句被切断",
        )

        backend_card = SettingCard(
            FIF.MICROPHONE, "识别方式", "本地模式不上传录音；说完停顿后自动发送"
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
        group.addSettingCard(silence_card)
        group.addSettingCard(merge_card)
        group.addSettingCard(threshold_card)
        group.addSettingCard(kws_card)
        group.addSettingCard(self.speech_adaptive_vad_card)
        group.addSettingCard(backend_card)
        group.addSettingCard(provider_card)
        group.addSettingCard(model_card)
        parent.addWidget(group)

    def _build_tts_section(self, parent: QVBoxLayout) -> None:
        group = SettingCardGroup("语音输出", self)

        self.tts_switch_card = SwitchSettingCard(
            FIF.MUSIC,
            "启用桌宠朗读",
            "回复完成后生成语音，并继续驱动现有 Live2D 口型",
        )

        self.tts_engine_card = SettingCard(
            FIF.MUSIC,
            "合成引擎",
            "Edge 使用在线预置音色；GPT-SoVITS 使用本机服务，保存时检查配置",
        )
        self.tts_engine_combo = ComboBox()
        self.tts_engine_combo.addItem("Edge TTS", userData="edge")
        self.tts_engine_combo.addItem("本地 GPT-SoVITS", userData="gpt-sovits")
        self.tts_engine_combo.setMinimumWidth(140)
        self.tts_engine_card.hBoxLayout.addWidget(self.tts_engine_combo)
        self.tts_engine_card.hBoxLayout.addSpacing(16)

        self.tts_status_card = SettingCard(
            FIF.ROBOT,
            "服务状态",
            "尚未检查",
        )
        self.tts_status_refresh_btn = ToolButton(FIF.SYNC)
        self.tts_status_refresh_btn.setFixedSize(32, 32)
        self.tts_status_refresh_btn.setToolTip("检查 TTS 服务")
        self.tts_status_refresh_btn.clicked.connect(
            self._request_tts_status_check
        )
        self.tts_status_card.hBoxLayout.addWidget(
            self.tts_status_refresh_btn
        )
        self.tts_status_card.hBoxLayout.addSpacing(16)

        self.tts_edge_voice_card = SettingCard(
            FIF.MUSIC,
            "Edge 音色",
            "微软语音名称，例如 zh-CN-XiaoyiNeural",
        )
        self.tts_edge_voice_input = LineEdit()
        self.tts_edge_voice_input.setMinimumWidth(150)
        self.tts_edge_voice_input.setPlaceholderText(DEFAULT_EDGE_VOICE)
        self.tts_edge_voice_card.hBoxLayout.addWidget(self.tts_edge_voice_input)
        self.tts_edge_voice_card.hBoxLayout.addSpacing(16)

        self.tts_edge_rate_card = SettingCard(
            FIF.STOP_WATCH,
            "Edge 语速",
            "相对语速，例如 +8% 或 -10%",
        )
        self.tts_edge_rate_input = LineEdit()
        self.tts_edge_rate_input.setMinimumWidth(120)
        self.tts_edge_rate_input.setPlaceholderText(DEFAULT_EDGE_RATE)
        self.tts_edge_rate_card.hBoxLayout.addWidget(self.tts_edge_rate_input)
        self.tts_edge_rate_card.hBoxLayout.addSpacing(16)

        self.tts_gpt_url_card = SettingCard(
            FIF.ROBOT,
            "GPT-SoVITS 服务",
            "api_v2 服务根地址；系统会自动追加 /tts",
        )
        self.tts_gpt_url_input = LineEdit()
        self.tts_gpt_url_input.setMinimumWidth(150)
        self.tts_gpt_url_input.setPlaceholderText(DEFAULT_GPT_SOVITS_URL)
        self.tts_gpt_url_card.hBoxLayout.addWidget(self.tts_gpt_url_input)
        self.tts_gpt_url_card.hBoxLayout.addSpacing(16)

        self.tts_gpt_reference_card = SettingCard(
            FIF.FOLDER,
            "参考音频",
            "选择本机 GPT-SoVITS 服务可访问的清晰人声音频",
        )
        self.tts_gpt_reference_input = LineEdit()
        self.tts_gpt_reference_input.setMinimumWidth(150)
        self.tts_gpt_reference_input.setPlaceholderText("参考音频路径")
        self.tts_gpt_reference_action = QAction(
            FIF.FOLDER.icon(),
            "选择参考音频",
            self,
        )
        self.tts_gpt_reference_action.setToolTip("选择参考音频")
        self.tts_gpt_reference_action.triggered.connect(
            self._pick_tts_reference_audio
        )
        self.tts_gpt_reference_input.addAction(
            self.tts_gpt_reference_action,
            QLineEdit.ActionPosition.TrailingPosition,
        )
        self.tts_gpt_reference_card.hBoxLayout.addWidget(
            self.tts_gpt_reference_input
        )
        self.tts_gpt_reference_card.hBoxLayout.addSpacing(16)

        self.tts_gpt_reference_text_card = SettingCard(
            FIF.EDIT,
            "参考文本",
            "必须与参考音频中说出的内容逐字对应",
        )
        self.tts_gpt_reference_text_input = LineEdit()
        self.tts_gpt_reference_text_input.setMinimumWidth(150)
        self.tts_gpt_reference_text_input.setPlaceholderText("参考音频的准确文本")
        self.tts_gpt_reference_text_card.hBoxLayout.addWidget(
            self.tts_gpt_reference_text_input
        )
        self.tts_gpt_reference_text_card.hBoxLayout.addSpacing(16)

        self.tts_gpt_speed_card = SettingCard(
            FIF.STOP_WATCH,
            "GPT-SoVITS 语速",
            "1.00 为原速",
        )
        self.tts_gpt_speed_input = DoubleSpinBox()
        self.tts_gpt_speed_input.setRange(0.5, 2.0)
        self.tts_gpt_speed_input.setSingleStep(0.05)
        self.tts_gpt_speed_input.setDecimals(2)
        self.tts_gpt_speed_input.setMinimumWidth(120)
        self.tts_gpt_speed_card.hBoxLayout.addWidget(self.tts_gpt_speed_input)
        self.tts_gpt_speed_card.hBoxLayout.addSpacing(16)

        self.tts_preview_card = SettingCard(
            FIF.MUSIC,
            "试听",
            "使用当前未保存配置，播放时同步主桌宠口型",
        )
        self.tts_preview_input = LineEdit()
        self.tts_preview_input.setMinimumWidth(150)
        self.tts_preview_input.setText(DEFAULT_TTS_PREVIEW_TEXT)
        self.tts_preview_action = QAction(
            FIF.PLAY.icon(),
            "开始试听",
            self,
        )
        self.tts_preview_action.setToolTip("开始试听")
        self.tts_preview_action.triggered.connect(
            self._on_tts_preview_action
        )
        self.tts_preview_input.addAction(
            self.tts_preview_action,
            QLineEdit.ActionPosition.TrailingPosition,
        )
        self.tts_preview_card.hBoxLayout.addWidget(self.tts_preview_input)
        self.tts_preview_card.hBoxLayout.addSpacing(16)

        group.addSettingCard(self.tts_switch_card)
        group.addSettingCard(self.tts_engine_card)
        group.addSettingCard(self.tts_status_card)
        group.addSettingCard(self.tts_edge_voice_card)
        group.addSettingCard(self.tts_edge_rate_card)
        group.addSettingCard(self.tts_gpt_url_card)
        group.addSettingCard(self.tts_gpt_reference_card)
        group.addSettingCard(self.tts_gpt_reference_text_card)
        group.addSettingCard(self.tts_gpt_speed_card)
        group.addSettingCard(self.tts_preview_card)
        parent.addWidget(group)

        self.tts_engine_combo.currentIndexChanged.connect(
            self._refresh_tts_controls
        )
        for field in (
            self.tts_edge_voice_input,
            self.tts_edge_rate_input,
            self.tts_gpt_url_input,
            self.tts_gpt_reference_input,
            self.tts_gpt_reference_text_input,
        ):
            field.textEdited.connect(self._mark_tts_status_unchecked)
        self.tts_gpt_speed_input.valueChanged.connect(
            self._mark_tts_status_unchecked
        )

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
        self._settings.app_config = load_app_config()
        self._settings.app_config["companionLive2D"] = path
        save_app_config(self._settings.app_config)
        self._refresh_avatar_card()
        InfoBar.success(
            "已设置桌宠形象", "已保存路径；重启桌宠后生效。", parent=self,
            position=InfoBarPosition.TOP, duration=3000,
        )

    def _clear_companion_live2d(self) -> None:
        self._settings.app_config = load_app_config()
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
        self.vision_ocr_card.setChecked(bool(self._vision.get("ocr_fallback_enabled", False)))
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
            "ocr_fallback_enabled": self.vision_ocr_card.isChecked(),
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
        self.speech_silence_input.setValue(
            float(self._speech.get("silence_seconds", _SPEECH_SILENCE_DEFAULT))
        )
        self.speech_merge_input.setValue(
            float(self._speech.get("merge_window_seconds", _SPEECH_MERGE_DEFAULT))
        )
        self.speech_threshold_input.setValue(
            float(self._speech.get("silence_threshold", _SPEECH_THRESHOLD_DEFAULT))
        )
        self.speech_kws_input.setValue(
            float(self._speech.get("kws_threshold", _SPEECH_KWS_THRESHOLD_DEFAULT))
        )
        self.speech_adaptive_vad_card.setChecked(
            bool(self._speech.get("adaptive_vad", True))
        )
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
            "silence_seconds": round(self.speech_silence_input.value(), 2),
            "merge_window_seconds": round(self.speech_merge_input.value(), 2),
            "silence_threshold": round(self.speech_threshold_input.value(), 4),
            "kws_threshold": round(self.speech_kws_input.value(), 2),
            "adaptive_vad": self.speech_adaptive_vad_card.isChecked(),
            "backend": self.speech_backend_combo.currentData() or "sherpa-onnx",
            "provider_id": (
                provider if isinstance(provider, str) and provider else None
            ),
            "model": self.speech_model_input.text().strip() or "whisper-1",
            "language": "zh",
        }

    def _refresh_tts_section(self) -> None:
        self.tts_switch_card.setChecked(
            bool(self._tts.get("voiceEnabled", True))
        )
        engine = tts_engine_id(self._tts)
        engine_index = self.tts_engine_combo.findData(engine)
        self.tts_engine_combo.blockSignals(True)
        self.tts_engine_combo.setCurrentIndex(max(engine_index, 0))
        self.tts_engine_combo.blockSignals(False)
        self.tts_edge_voice_input.setText(
            str(self._tts.get("voiceName") or DEFAULT_EDGE_VOICE)
        )
        self.tts_edge_rate_input.setText(
            str(self._tts.get("voiceRate") or DEFAULT_EDGE_RATE)
        )
        self.tts_gpt_url_input.setText(
            str(
                self._tts.get("ttsGptSovitsBaseUrl")
                or DEFAULT_GPT_SOVITS_URL
            )
        )
        self.tts_gpt_reference_input.setText(
            str(self._tts.get("ttsGptSovitsReferenceAudio") or "")
        )
        self.tts_gpt_reference_text_input.setText(
            str(self._tts.get("ttsGptSovitsReferenceText") or "")
        )
        try:
            speed = float(
                self._tts.get(
                    "ttsGptSovitsSpeed",
                    DEFAULT_GPT_SOVITS_SPEED,
                )
            )
        except (TypeError, ValueError):
            speed = DEFAULT_GPT_SOVITS_SPEED
        self.tts_gpt_speed_input.setValue(min(2.0, max(0.5, speed)))
        self._refresh_tts_controls()

    def _refresh_tts_controls(self, _value: Any = None) -> None:
        is_edge = self.tts_engine_combo.currentData() == "edge"
        self.tts_edge_voice_card.setEnabled(is_edge)
        self.tts_edge_rate_card.setEnabled(is_edge)
        self.tts_gpt_url_card.setEnabled(not is_edge)
        self.tts_gpt_reference_card.setEnabled(not is_edge)
        self.tts_gpt_reference_text_card.setEnabled(not is_edge)
        self.tts_gpt_speed_card.setEnabled(not is_edge)
        self._mark_tts_status_unchecked()

    def _collect_tts_from_ui(self) -> dict[str, Any]:
        engine = self.tts_engine_combo.currentData()
        return {
            "voiceEnabled": self.tts_switch_card.isChecked(),
            "ttsEngine": (
                engine
                if isinstance(engine, str) and engine
                else "edge"
            ),
            "voiceName": (
                self.tts_edge_voice_input.text().strip()
                or DEFAULT_EDGE_VOICE
            ),
            "voiceRate": (
                self.tts_edge_rate_input.text().strip()
                or DEFAULT_EDGE_RATE
            ),
            "ttsGptSovitsBaseUrl": (
                self.tts_gpt_url_input.text().strip()
                or DEFAULT_GPT_SOVITS_URL
            ),
            "ttsGptSovitsReferenceAudio": (
                self.tts_gpt_reference_input.text().strip()
            ),
            "ttsGptSovitsReferenceText": (
                self.tts_gpt_reference_text_input.text().strip()
            ),
            "ttsGptSovitsSpeed": self.tts_gpt_speed_input.value(),
            "ttsGptSovitsTextLanguage": str(
                self._tts.get("ttsGptSovitsTextLanguage") or "zh"
            ),
            "ttsGptSovitsPromptLanguage": str(
                self._tts.get("ttsGptSovitsPromptLanguage") or "zh"
            ),
            "ttsGptSovitsTimeoutSeconds": self._tts.get(
                "ttsGptSovitsTimeoutSeconds",
                60,
            ),
        }

    def _pick_tts_reference_audio(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择 GPT-SoVITS 参考音频",
            "",
            "音频文件 (*.wav *.mp3 *.flac *.ogg *.m4a);;所有文件 (*.*)",
        )
        if path:
            self.tts_gpt_reference_input.setText(path)
            self._mark_tts_status_unchecked()

    def _set_tts_status(self, state: str, message: str) -> None:
        labels = {
            "unchecked": "未检查",
            "checking": "正在检查",
            "unconfigured": "未配置",
            "offline": "服务离线",
            "timeout": "连接超时",
            "route-missing": "路由错误",
            "reachable": "服务在线",
            "synthesizing": "正在合成",
            "playing": "正在播放",
            "ready": "可以使用",
            "model-not-loaded": "模型未加载",
            "invalid-reference": "参考音频错误",
            "cancelled": "已停止",
            "failed": "失败",
        }
        label = labels.get(state, state or "未知")
        detail = str(message or "").strip()
        self.tts_status_card.setContent(
            f"{label} · {detail}" if detail else label
        )
        self.tts_status_card.setToolTip(detail)

    def _mark_tts_status_unchecked(self, _value: Any = None) -> None:
        if self._tts_preview_request_id:
            return
        self._tts_status_request_id = ""
        self.tts_status_refresh_btn.setEnabled(True)
        engine = self.tts_engine_combo.currentData()
        message = (
            "点击试听验证 Edge 网络与音色。"
            if engine == "edge"
            else "检查服务后，再用试听验证模型和参考音频。"
        )
        self._set_tts_status("unchecked", message)

    def _request_tts_status_check(self) -> None:
        if self._tts_preview_request_id:
            return
        request_id = uuid.uuid4().hex
        config = self._collect_tts_from_ui()
        self._tts_status_request_id = request_id
        self.tts_status_refresh_btn.setEnabled(False)
        self._set_tts_status("checking", "正在连接 TTS 服务...")

        def worker() -> None:
            try:
                result = probe_tts_service(config)
                state, message = result.state, result.message
            except Exception as exc:  # noqa: BLE001
                state, message = "failed", f"服务检查失败: {exc}"
            self._tts_status_checked.emit(request_id, state, message)

        threading.Thread(target=worker, daemon=True).start()

    def _on_tts_status_checked(
        self,
        request_id: str,
        state: str,
        message: str,
    ) -> None:
        if request_id != self._tts_status_request_id:
            return
        self._tts_status_request_id = ""
        self.tts_status_refresh_btn.setEnabled(True)
        self._set_tts_status(state, message)
        if state not in {"reachable"}:
            InfoBar.error(
                "TTS 服务检查失败",
                message,
                parent=self,
                position=InfoBarPosition.TOP,
                duration=5000,
            )

    def _set_tts_preview_busy(
        self,
        busy: bool,
        *,
        cancelling: bool = False,
    ) -> None:
        self.tts_preview_action.setIcon(
            FIF.PAUSE.icon() if busy else FIF.PLAY.icon()
        )
        self.tts_preview_action.setToolTip(
            "正在停止试听"
            if cancelling
            else "停止试听"
            if busy
            else "开始试听"
        )
        self.tts_preview_action.setEnabled(not cancelling)
        self.tts_status_refresh_btn.setEnabled(not busy)

    def _on_tts_preview_action(self) -> None:
        if self._tts_preview_request_id:
            request_id = self._tts_preview_request_id
            self._set_tts_preview_busy(True, cancelling=True)
            self._set_tts_status("cancelled", "正在停止试听...")
            self.tts_preview_cancel_requested.emit(request_id)
            return
        self._request_tts_preview()

    def _request_tts_preview(self) -> None:
        config = self._collect_tts_from_ui()
        errors = validate_tts_config(config)
        text = self.tts_preview_input.text().strip()
        if not text:
            errors.append("试听文本不能为空")
        if errors:
            message = "；".join(errors)
            self._set_tts_status("unconfigured", message)
            InfoBar.error(
                "无法试听",
                message,
                parent=self,
                position=InfoBarPosition.TOP,
                duration=5000,
            )
            return

        request_id = uuid.uuid4().hex
        self._tts_status_request_id = ""
        self._tts_preview_request_id = request_id
        self._set_tts_preview_busy(True)
        self._set_tts_status("synthesizing", "正在生成试听语音...")
        self.tts_preview_requested.emit(request_id, text, config)

    def handle_tts_preview_state(
        self,
        request_id: str,
        state: str,
        message: str,
    ) -> None:
        """接收主桌宠播放器状态；过期试听结果不会覆盖当前请求。"""
        if request_id != self._tts_preview_request_id:
            return
        if state in {"synthesizing", "playing"}:
            self._set_tts_status(state, message)
            return

        self._tts_preview_request_id = ""
        self._set_tts_preview_busy(False)
        if state == "completed":
            self._set_tts_status("ready", message)
            InfoBar.success(
                "试听完成",
                message,
                parent=self,
                position=InfoBarPosition.TOP,
                duration=3000,
            )
            return
        if state == "cancelled":
            self._set_tts_status("cancelled", message)
            return

        failure_state = classify_tts_failure(message)
        self._set_tts_status(failure_state, message)
        InfoBar.error(
            "TTS 试听失败",
            message,
            parent=self,
            position=InfoBarPosition.TOP,
            duration=6000,
        )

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
        chip_labels = list(assignments) if assignments else ["未设为默认"]
        # 单价直接标在列表上，用户不用逐个点开编辑框确认有没有配
        pricing = normalize_pricing(provider.get("pricing"))
        chip_labels.append(
            f"输入 ¥{pricing['input']:g}/M · 输出 ¥{pricing['output']:g}/M"
            if pricing
            else "未定价"
        )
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

    def _confirm_dialog(self, title: str, message: str) -> bool:
        """手动构造 QMessageBox，避免深色主题下文字不可见。"""
        dialog = QMessageBox()
        dialog.setWindowTitle(title)
        dialog.setIcon(QMessageBox.Icon.Question)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(message)
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        dialog.setDefaultButton(QMessageBox.StandardButton.No)
        dialog.setStyleSheet(
            "QMessageBox{background:#2d2d30;color:#e8eaed}"
            "QMessageBox QLabel{color:#e8eaed}"
            "QMessageBox QPushButton{min-width:72px;min-height:28px;border:1px solid #5a5a5e;"
            "border-radius:4px;background:#3c3c3c;color:#e8eaed;padding:0 16px}"
            "QMessageBox QPushButton:hover{background:#505050;border-color:#7a7a7e}"
        )
        return dialog.exec() == QMessageBox.StandardButton.Yes

    def _error_dialog(self, title: str, message: str) -> None:
        """手动构造 QMessageBox.critical 替代，避免深色主题下文字不可见。"""
        dialog = QMessageBox()
        dialog.setWindowTitle(title)
        dialog.setIcon(QMessageBox.Icon.Critical)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(message)
        dialog.setStandardButtons(QMessageBox.StandardButton.Ok)
        dialog.setDefaultButton(QMessageBox.StandardButton.Ok)
        dialog.setStyleSheet(
            "QMessageBox{background:#2d2d30;color:#e8eaed}"
            "QMessageBox QLabel{color:#e8eaed}"
            "QMessageBox QPushButton{min-width:72px;min-height:28px;border:1px solid #5a5a5e;"
            "border-radius:4px;background:#3c3c3c;color:#e8eaed;padding:0 16px}"
            "QMessageBox QPushButton:hover{background:#505050;border-color:#7a7a7e}"
        )
        dialog.exec()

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
        answer = self._confirm_dialog("删除模型", f"确定删除 {name} 吗？")
        if answer != QMessageBox.StandardButton.Yes:
            return

        self._settings.providers = [
            p for p in self._settings.providers if p.get("id") != provider_id
        ]
        if self._settings.selected_provider_id == provider_id:
            self._settings.selected_provider_id = None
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

    def _save(self) -> None:
        self._sync_combo_values_from_ui()
        new_vision = self._collect_vision_from_ui()
        new_speech = self._collect_speech_from_ui()
        new_tts = self._collect_tts_from_ui()
        tts_errors = (
            validate_tts_config(new_tts)
            if new_tts["voiceEnabled"]
            else []
        )
        if tts_errors:
            self.status_label.setText("语音输出配置未通过检查。")
            InfoBar.error(
                "无法保存语音输出",
                "；".join(tts_errors),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=5000,
            )
            return
        vision_changed = new_vision != {
            k: self._vision.get(k) for k in new_vision
        }
        try:
            # Other cached settings pages may have saved theme/capabilities meanwhile.
            self._settings.app_config = load_app_config()
            self._settings.app_config["speechInputEnabled"] = new_speech["enabled"]
            self._settings.app_config["speechAlwaysListeningEnabled"] = new_speech[
                "always_listening"
            ]
            self._settings.app_config["speechWakeWords"] = new_speech["wake_words"]
            self._settings.app_config["speechWakeWordRequired"] = new_speech[
                "wake_required"
            ]
            self._settings.app_config["speechSilenceSeconds"] = new_speech[
                "silence_seconds"
            ]
            self._settings.app_config["speechMergeWindowSeconds"] = new_speech[
                "merge_window_seconds"
            ]
            self._settings.app_config["speechSilenceThreshold"] = new_speech[
                "silence_threshold"
            ]
            self._settings.app_config["speechKwsThreshold"] = new_speech["kws_threshold"]
            self._settings.app_config["speechAdaptiveVad"] = new_speech["adaptive_vad"]
            self._settings.app_config["speechBackend"] = new_speech["backend"]
            self._settings.app_config["speechProviderId"] = new_speech["provider_id"]
            self._settings.app_config["speechModel"] = new_speech["model"]
            self._settings.app_config["speechLanguage"] = new_speech["language"]
            self._settings.app_config.update(new_tts)
            save_provider_settings(self._settings)
            save_vision_settings(new_vision)
        except OSError as e:
            self._error_dialog("保存失败", str(e))
            return
        self._vision.update(new_vision)
        self._speech.update(new_speech)
        self._tts.update(new_tts)
        if vision_changed:
            # 通知外层重启 vision_watcher，让开关/间隔/模型改动立即生效。
            self.vision_settings_changed.emit()
        self.status_label.setText("已保存。")
        InfoBar.success(
            "已保存",
            "模型、感知与语音设置已写入；语音输出会在下一次朗读时生效。",
            parent=self,
            position=InfoBarPosition.TOP,
            duration=2000,
        )
