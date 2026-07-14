"""添加 / 编辑模型 Provider 的独立对话框。

与设置中心主页分离：列表在设置页，填写表单在弹窗里。
"""
from __future__ import annotations

import threading
from typing import Any, Optional

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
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
    PasswordLineEdit,
    PrimaryPushButton,
    PushButton,
    SubtitleLabel,
)

from .provider_client import ModelConfig, test_connection
from .settings_store import new_provider_id, normalize_base_url
from . import settings_ui as sui

PROVIDER_TYPES = (
    ("openai-compatible", "OpenAI compatible"),
    ("ollama", "Ollama"),
    ("lm-studio", "LM Studio"),
)


class _TestSignals(QObject):
    done = Signal(bool, str)


class ProviderEditDialog(QDialog):
    """新建或编辑一条模型配置。accept 后用 result_provider() 取结果。"""

    def __init__(
        self,
        parent=None,
        *,
        provider: Optional[dict[str, Any]] = None,
    ) -> None:
        super().__init__(parent)
        self._provider = dict(provider) if provider else None
        self._editing_id: str | None = (
            str(provider["id"]) if provider and provider.get("id") else None
        )
        self._result: dict[str, Any] | None = None
        self._test_signals = _TestSignals()
        self._test_signals.done.connect(self._on_test_done)

        self.setWindowTitle("编辑模型" if self._editing_id else "添加模型")
        self.setModal(True)
        self.setMinimumWidth(480)
        self.resize(500, 520)
        self._build_ui()
        if self._provider:
            self._load(self._provider)
        else:
            self._apply_type_defaults()
        self.name_input.setFocus()

    def result_provider(self) -> dict[str, Any] | None:
        return self._result

    def _build_ui(self) -> None:
        c = sui.colors()
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 16)
        root.setSpacing(14)

        root.addWidget(
            SubtitleLabel("编辑模型" if self._editing_id else "添加模型")
        )
        title = CaptionLabel(
            "修改后点「确定」写回列表；记得在设置页点「保存设置」落盘。"
            if self._editing_id
            else "填写连接信息后可先「测试连接」，再点「确定」加入列表。"
        )
        title.setWordWrap(True)
        root.addWidget(title)

        form_host = QWidget()
        form_host.setObjectName("providerFormPanel")
        form_host.setStyleSheet(sui.panel_qss("providerFormPanel"))
        form_layout = QVBoxLayout(form_host)
        form_layout.setContentsMargins(16, 14, 16, 14)
        form_layout.setSpacing(4)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(12)
        form.setContentsMargins(0, 0, 0, 0)

        self.name_input = LineEdit()
        self.name_input.setPlaceholderText("例如：本地 LM Studio")
        self.type_combo = ComboBox()
        for value, label in PROVIDER_TYPES:
            self.type_combo.addItem(label, userData=value)
        self.type_combo.currentIndexChanged.connect(self._on_type_changed)

        self.base_url_input = LineEdit()
        self.base_url_input.setPlaceholderText("例如：http://localhost:1234")
        self.api_key_input = PasswordLineEdit()
        self.api_key_input.setPlaceholderText("云端填写 API Key，本地可留空")
        self.model_input = LineEdit()
        self.model_input.setPlaceholderText("例如：gpt-4o-mini")
        self.temperature_input = DoubleSpinBox()
        self.temperature_input.setRange(0.0, 2.0)
        self.temperature_input.setSingleStep(0.1)
        self.temperature_input.setDecimals(2)
        self.temperature_input.setValue(0.7)
        self.enabled_input = QCheckBox("启用此模型")
        self.enabled_input.setChecked(True)

        form.addRow(BodyLabel("名称"), self.name_input)
        form.addRow(BodyLabel("协议类型"), self.type_combo)
        form.addRow(BodyLabel("Base URL"), self.base_url_input)
        form.addRow(BodyLabel("API Key"), self.api_key_input)
        form.addRow(BodyLabel("模型"), self.model_input)
        form.addRow(BodyLabel("温度"), self.temperature_input)
        form.addRow("", self.enabled_input)
        form_layout.addLayout(form)
        root.addWidget(form_host)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet(
            f"color:{c['text_secondary']}; font-size:12px; min-height:18px;"
        )
        root.addWidget(self.status_label)

        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.test_btn = PushButton("测试连接")
        self.test_btn.clicked.connect(self._test_connection)
        actions.addWidget(self.test_btn)
        actions.addStretch(1)
        cancel_btn = PushButton("取消")
        cancel_btn.clicked.connect(self.reject)
        ok_btn = PrimaryPushButton("确定")
        ok_btn.setDefault(True)
        ok_btn.clicked.connect(self._on_accept)
        actions.addWidget(cancel_btn)
        actions.addWidget(ok_btn)
        root.addLayout(actions)

    def _load(self, provider: dict[str, Any]) -> None:
        self.name_input.setText(str(provider.get("name") or ""))
        type_idx = self.type_combo.findData(provider.get("type", "openai-compatible"))
        self.type_combo.setCurrentIndex(max(type_idx, 0))
        self.base_url_input.setText(str(provider.get("baseUrl") or ""))
        self.api_key_input.setText(str(provider.get("apiKey") or ""))
        self.model_input.setText(str(provider.get("model") or ""))
        try:
            self.temperature_input.setValue(float(provider.get("temperature", 0.7)))
        except (TypeError, ValueError):
            self.temperature_input.setValue(0.7)
        self.enabled_input.setChecked(bool(provider.get("enabled", True)))

    def _apply_type_defaults(self) -> None:
        self._on_type_changed()

    def _on_type_changed(self, *_args) -> None:
        provider_type = self.type_combo.currentData()
        current_base = self.base_url_input.text().strip()
        known = {"http://localhost:11434", "http://localhost:1234"}
        if provider_type == "ollama":
            if not current_base or current_base in known:
                self.base_url_input.setText("http://localhost:11434")
            self.model_input.setPlaceholderText("例如：qwen2.5:7b / llama3.1:8b")
        elif provider_type == "lm-studio":
            if not current_base or current_base in known:
                self.base_url_input.setText("http://localhost:1234")
            self.model_input.setPlaceholderText("例如：local-model")
        else:
            self.model_input.setPlaceholderText("例如：gpt-4o-mini")

    def _build_provider(self) -> dict[str, Any] | None:
        name = self.name_input.text().strip() or "未命名模型"
        base_url = normalize_base_url(self.base_url_input.text())
        model = self.model_input.text().strip()
        if not base_url or not model:
            QMessageBox.warning(self, "缺少信息", "请填写 Base URL 和模型。")
            return None
        return {
            "id": self._editing_id or new_provider_id(),
            "name": name,
            "type": self.type_combo.currentData(),
            "baseUrl": base_url,
            "apiKey": self.api_key_input.text().strip(),
            "model": model,
            "temperature": self.temperature_input.value(),
            "enabled": self.enabled_input.isChecked(),
        }

    def _on_accept(self) -> None:
        provider = self._build_provider()
        if provider is None:
            return
        self._result = provider
        self.accept()

    def _test_connection(self) -> None:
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
            InfoBar.success(
                "连接成功", msg, parent=self, position=InfoBarPosition.TOP, duration=3000
            )
        else:
            InfoBar.error(
                "连接失败", msg, parent=self, position=InfoBarPosition.TOP, duration=4000
            )
