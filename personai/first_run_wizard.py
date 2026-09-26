"""Native first-run wizard shown before background services start."""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import (
    QCheckBox,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWizard,
    QWizardPage,
)

from .first_run import OptionalCapabilities, complete_first_run, detect_optional_capabilities
from .provider_edit_dialog import ProviderEditDialog


class _WelcomePage(QWizardPage):
    def __init__(self) -> None:
        super().__init__()
        self.setTitle("欢迎使用 PersonAI")
        self.setSubTitle("先完成模型连接和本机能力选择。")
        layout = QVBoxLayout(self)
        text = QLabel("配置只保存在这台电脑上，之后可在设置中心随时修改。")
        text.setWordWrap(True)
        layout.addWidget(text)
        layout.addStretch(1)


class _ProviderPage(QWizardPage):
    def __init__(self) -> None:
        super().__init__()
        self.setTitle("连接模型")
        self.setSubTitle("云端服务填写 API Key；Ollama 和 LM Studio 可以留空。")
        self.provider: dict[str, Any] | None = None

        layout = QVBoxLayout(self)
        self.status = QLabel("尚未配置模型")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self.configure_button = QPushButton("配置模型")
        self.configure_button.clicked.connect(self._configure)
        layout.addWidget(self.configure_button)

        self.skip = QCheckBox("稍后在设置中心配置")
        self.skip.toggled.connect(self.completeChanged.emit)
        layout.addWidget(self.skip)
        layout.addStretch(1)

    def isComplete(self) -> bool:  # noqa: N802 - Qt API
        return self.provider is not None or self.skip.isChecked()

    def _configure(self) -> None:
        dialog = ProviderEditDialog(self, provider=self.provider)
        if dialog.exec() != ProviderEditDialog.DialogCode.Accepted:
            return
        provider = dialog.result_provider()
        if provider is None:
            return
        self.provider = provider
        self.skip.setChecked(False)
        self.configure_button.setText("修改模型")
        self.status.setText(
            f"{provider.get('name') or '未命名模型'}  ·  {provider.get('model') or ''}"
        )
        self.completeChanged.emit()


class _CapabilitiesPage(QWizardPage):
    def __init__(self, available: OptionalCapabilities) -> None:
        super().__init__()
        self.setTitle("选择本机能力")
        self.setSubTitle("未安装依赖的能力可稍后通过可选依赖包启用。")
        layout = QVBoxLayout(self)

        self.speech_input = self._option(
            "语音输入",
            available.speech_input,
            checked=False,
        )
        self.speech_output = self._option(
            "语音输出",
            available.speech_output,
            checked=available.speech_output,
        )
        self.vision = self._option(
            "屏幕感知",
            available.vision,
            checked=False,
        )
        for option in (self.speech_input, self.speech_output, self.vision):
            layout.addWidget(option)
        layout.addStretch(1)

    @staticmethod
    def _option(title: str, available: bool, *, checked: bool) -> QCheckBox:
        suffix = "" if available else "（未安装）"
        option = QCheckBox(title + suffix)
        option.setEnabled(available)
        option.setChecked(available and checked)
        return option


class FirstRunWizard(QWizard):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("PersonAI 首次启动")
        self.setMinimumSize(560, 410)
        self.setOption(QWizard.WizardOption.NoBackButtonOnStartPage, True)
        self.setButtonText(QWizard.WizardButton.NextButton, "下一步")
        self.setButtonText(QWizard.WizardButton.BackButton, "上一步")
        self.setButtonText(QWizard.WizardButton.FinishButton, "完成")
        self.setButtonText(QWizard.WizardButton.CancelButton, "关闭")

        self.addPage(_WelcomePage())
        self.provider_page = _ProviderPage()
        self.addPage(self.provider_page)
        self.capabilities_page = _CapabilitiesPage(detect_optional_capabilities())
        self.addPage(self.capabilities_page)

    def _wizard_error_dialog(title: str, message: str) -> None:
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

    def accept(self) -> None:
        try:
            complete_first_run(
                provider=self.provider_page.provider,
                speech_input_enabled=self.capabilities_page.speech_input.isChecked(),
                speech_output_enabled=self.capabilities_page.speech_output.isChecked(),
                vision_enabled=self.capabilities_page.vision.isChecked(),
            )
        except Exception as exc:  # noqa: BLE001
            self._wizard_error_dialog("保存失败", str(exc))
            return
        super().accept()
