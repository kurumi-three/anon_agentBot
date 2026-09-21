"""Plugin settings. Package IO and MCP startup never run on the GUI thread."""
from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QMessageBox, QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel, CaptionLabel, LineEdit, ListWidget, PushButton, SubtitleLabel

from . import settings_ui as sui
from .config import get_app_root
from .plugins.manager import default_python, get_plugin_manager
from .plugins.package import PluginError


class _Signals(QObject):
    finished = Signal(bool, str)


class PluginsPage(QWidget):
    def __init__(self, parent=None, *, manager=None):
        super().__init__(parent)
        self.setObjectName("pluginsPage")
        self.manager = manager or get_plugin_manager()
        self._rows = []
        self._running = 0
        self._signals = _Signals(self)
        self._signals.finished.connect(self._finished)
        root = QVBoxLayout(self)
        root.setContentsMargins(*sui.page_margins())
        root.addWidget(SubtitleLabel("插件"))
        self.caption = CaptionLabel(
            "可信本地 Python MCP 插件 · 安装不会运行代码，启用才会启动检查。"
            "\n按需启动，无常驻插件进程；每次工具操作仍需确认。权限说明不是系统沙箱。"
        )
        self.caption.setWordWrap(True)
        root.addWidget(self.caption)
        actions = QHBoxLayout()
        self.folder_button = PushButton("安装文件夹")
        self.zip_button = PushButton("安装 ZIP")
        self.example_button = PushButton("安装文本示例")
        self.refresh_button = PushButton("刷新")
        for button in (self.folder_button, self.zip_button, self.example_button, self.refresh_button):
            actions.addWidget(button)
        root.addLayout(actions)
        self.plugin_list = ListWidget()
        self.plugin_list.setMinimumHeight(150)
        self.plugin_list.setMaximumHeight(260)
        root.addWidget(self.plugin_list)
        self.details = BodyLabel("选择插件查看详情。")
        self.details.setTextFormat(Qt.TextFormat.PlainText)
        self.details.setWordWrap(True)
        root.addWidget(self.details)
        interpreter_row = QHBoxLayout()
        self.python_edit = LineEdit()
        self.python_edit.setPlaceholderText("已安装的 Python 解释器绝对路径（不自动安装依赖）")
        self.python_button = PushButton("选择 Python")
        interpreter_row.addWidget(self.python_edit, 1)
        interpreter_row.addWidget(self.python_button)
        root.addLayout(interpreter_row)
        controls = QHBoxLayout()
        self.enable_button = PushButton("信任并启用")
        self.disable_button = PushButton("停用 / 停止")
        self.uninstall_button = PushButton("卸载程序")
        for button in (self.enable_button, self.disable_button, self.uninstall_button):
            controls.addWidget(button)
        root.addLayout(controls)
        self.status = CaptionLabel("")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        root.addStretch(1)
        self.folder_button.clicked.connect(self._choose_folder)
        self.zip_button.clicked.connect(self._choose_zip)
        self.example_button.clicked.connect(self._install_example)
        self.refresh_button.clicked.connect(self.refresh)
        self.python_button.clicked.connect(self._choose_python)
        self.plugin_list.currentRowChanged.connect(self._selection)
        self.enable_button.clicked.connect(self._enable)
        self.disable_button.clicked.connect(self._disable)
        self.uninstall_button.clicked.connect(self._uninstall)
        self.refresh()

    def _selected(self):
        index = self.plugin_list.currentRow()
        return self._rows[index] if 0 <= index < len(self._rows) else None

    def refresh(self):
        previous = self._selected()
        selected_id = previous["id"] if previous else ""
        try:
            rows = self.manager.list_plugins()
        except Exception as exc:
            self.status.setText(str(exc))
            rows = []
        self.plugin_list.blockSignals(True)
        self.plugin_list.clear()
        self._rows = rows
        for row in rows:
            state = "运行中" if row["busy"] else ("已启用" if row["enabled"] else "未启用")
            if row.get("error"):
                state += " · 有错误"
            self.plugin_list.addItem(f"{row['manifest']['name']}  {row['manifest']['version']}  · {state}")
        index = next((i for i, row in enumerate(rows) if row["id"] == selected_id), 0)
        self.plugin_list.setCurrentRow(index if rows else -1)
        self.plugin_list.blockSignals(False)
        self._selection()

    def _selection(self, *_args):
        row = self._selected()
        if row:
            manifest = row["manifest"]
            permissions = "；".join(manifest["permissions"]) or "未声明额外用途"
            names = "、".join(t["name"] for t in row["tools"]) or "启用检查后获取"
            self.details.setText(
                f"{manifest['description']}\nID：{row['id']}\n来源：{row.get('source') or '本地安装'}\n"
                f"入口：{manifest['runtime']['entry']}\n权限用途（作者声明）：{permissions}\n"
                f"工具：{names}\n最近错误：{row.get('error') or '无'}\n"
                "卸载保留独立数据目录；插件输出的路径不会自动登记为交付成果。"
            )
            self.python_edit.setText(row.get("python") or default_python())
        else:
            self.details.setText("尚无插件。可安装自带的只读文本示例；不会自动启用。")
            self.python_edit.setText(default_python())
        self._buttons()

    def _buttons(self):
        row = self._selected()
        for button in (self.folder_button, self.zip_button, self.example_button,
                       self.python_button, self.refresh_button):
            button.setEnabled(self._running == 0)
        self.python_edit.setEnabled(self._running == 0)
        self.plugin_list.setEnabled(self._running == 0)
        self.enable_button.setEnabled(bool(row) and not row["enabled"] and self._running == 0)
        self.disable_button.setEnabled(bool(row) and self._running < 2
                                       and (row["enabled"] or row["busy"] or self._running > 0))
        self.uninstall_button.setEnabled(bool(row) and not row["enabled"]
                                         and not row["busy"] and self._running == 0)

    def _run(self, operation, message, *, interrupt=False):
        if self._running and not interrupt:
            return
        if self._running >= 2:
            return
        self._running += 1
        self.status.setText("正在处理…（不会自动重试）")
        self._buttons()
        signals = self._signals

        def work():
            try:
                operation()
                ok, text = True, message
            except Exception as exc:
                ok = False
                text = str(exc) if isinstance(exc, (PluginError, OSError)) else f"操作失败（{type(exc).__name__}）。"
            try:
                signals.finished.emit(ok, text)
            except RuntimeError:
                pass  # Settings widget was destroyed; host lifecycle still owns processes.
        threading.Thread(target=work, name="plugin-settings", daemon=True).start()

    def _finished(self, ok, text):
        self._running = max(0, self._running - 1)
        self.status.setText(text if ok else "失败：" + text)
        self.refresh()

    def _choose_folder(self):
        value = QFileDialog.getExistingDirectory(self, "选择含 plugin.json 的插件文件夹")
        if value:
            self._run(lambda: self.manager.install(Path(value)), "安装完成，尚未启用。")

    def _choose_zip(self):
        value, _ = QFileDialog.getOpenFileName(self, "安装插件 ZIP", "", "插件包 (*.zip)")
        if value:
            self._run(lambda: self.manager.install(Path(value)), "安装完成，尚未启用。")

    def _install_example(self):
        source = get_app_root() / "examples" / "plugins" / "text-utils"
        self._run(lambda: self.manager.install(source), "文本示例已安装，尚未启用。")

    def _choose_python(self):
        value, _ = QFileDialog.getOpenFileName(self, "选择 Python 解释器", self.python_edit.text())
        if value:
            self.python_edit.setText(value)

    def _enable(self):
        row = self._selected()
        if not row:
            return
        interpreter = self.python_edit.text().strip()
        dialog = QMessageBox(self)
        dialog.setWindowTitle("确认信任本地插件")
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(
            f"将运行 {row['manifest']['name']}：\nPython：{interpreter}\n"
            f"入口：{row['manifest']['runtime']['entry']}\n"
            f"包指纹：{row['digest']}\n\n"
            "启用检查本身会执行插件代码。它以当前用户身份运行，可能访问文件、网络或运行程序。"
            "子进程和 MCP 不是安全沙箱，权限用途说明也不是系统限制。\n\n"
            "程序不会传入模型密钥或整套配置，但无法阻止可信本地代码自行访问系统。"
            "请只启用你信任的来源。是否继续？"
        )
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        dialog.setDefaultButton(QMessageBox.StandardButton.No)
        if dialog.exec() == QMessageBox.StandardButton.Yes:
            self._run(lambda: self.manager.enable(row["id"], trusted=True, python=interpreter,
                                                 expected_digest=row["digest"]),
                      "插件已启用；下轮对话可调用，每次操作仍需确认。")

    def _disable(self):
        row = self._selected()
        if row:
            self._run(lambda: self.manager.disable(row["id"]),
                      "已停用并请求停止在途操作；已发生的操作不会自动撤销。", interrupt=True)

    def _uninstall(self):
        row = self._selected()
        if row and QMessageBox.question(
            self, "卸载插件程序", "移除所选插件程序？独立数据目录将保留，不删除用户资料。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            self._run(lambda: self.manager.uninstall(row["id"]), "已卸载程序，插件数据保留。")
