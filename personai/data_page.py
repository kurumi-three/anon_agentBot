"""设置中心 · 数据管理页。

- 显示 `.personai` 路径与体积
- 在资源管理器中打开
- 导出 zip 备份（默认不含本地语音/Live2D 大模型）
- 清空运行时数据（默认保留 packs / API 配置 / 应用配置 / 本地下载模型）
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QMessageBox, QVBoxLayout, QWidget

from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    FluentIcon as FIF,
    InfoBar,
    InfoBarPosition,
    PrimaryPushButton,
    PushButton,
    SubtitleLabel,
)

from . import data_manager


class DataPage(QWidget):
    """数据目录：位置 / 备份 / 清空。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("dataPage")
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 20)
        root.setSpacing(12)

        root.addWidget(SubtitleLabel("数据管理"))
        hint = CaptionLabel(
            "所有运行时配置、记忆、任务与感知快照都在本地数据目录。"
            "可随时导出备份；清空时默认保留知识包、模型 API 配置与本地下载的语音/Live2D 模型。"
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

        # —— 路径 ——
        root.addWidget(BodyLabel("数据目录"))
        self.path_label = BodyLabel("—")
        self.path_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.path_label.setWordWrap(True)
        root.addWidget(self.path_label)

        self.size_label = CaptionLabel("")
        self.size_label.setWordWrap(True)
        root.addWidget(self.size_label)

        path_btns = QHBoxLayout()
        open_btn = PrimaryPushButton(FIF.FOLDER, "打开目录")
        open_btn.clicked.connect(self._open_dir)
        refresh_btn = PushButton(FIF.SYNC, "刷新")
        refresh_btn.clicked.connect(self.refresh)
        path_btns.addWidget(open_btn)
        path_btns.addWidget(refresh_btn)
        path_btns.addStretch(1)
        root.addLayout(path_btns)

        # —— 导出 ——
        root.addWidget(BodyLabel("导出备份"))
        export_hint = CaptionLabel(
            "打包为 zip。默认不含 speech-models / live2d-models / logs / tts-cache，"
            "以控制体积；需要完整迁移时可勾选下方选项。"
        )
        export_hint.setWordWrap(True)
        root.addWidget(export_hint)

        self.chk_models = CheckBox("包含本地语音与 Live2D 模型（体积可能很大）")
        self.chk_logs = CheckBox("包含日志")
        self.chk_tts = CheckBox("包含 TTS 缓存")
        root.addWidget(self.chk_models)
        root.addWidget(self.chk_logs)
        root.addWidget(self.chk_tts)

        export_btn = PrimaryPushButton(FIF.SAVE, "导出为 zip…")
        export_btn.clicked.connect(self._export)
        root.addWidget(export_btn, 0, Qt.AlignmentFlag.AlignLeft)

        # —— 清空 ——
        root.addWidget(BodyLabel("清空运行时数据"))
        clear_hint = CaptionLabel(
            "将删除记忆、任务、画布状态、感知快照、运行状态、成员列表等。"
            "默认保留：packs、model-providers.json、app-config / mode-state / sidecar-config、"
            "speech-models、live2d-models。"
        )
        clear_hint.setWordWrap(True)
        root.addWidget(clear_hint)

        clear_btn = PushButton(FIF.DELETE, "清空运行时数据…")
        clear_btn.clicked.connect(self._clear)
        root.addWidget(clear_btn, 0, Qt.AlignmentFlag.AlignLeft)

        root.addStretch(1)

    def refresh(self) -> None:
        stats = data_manager.data_dir_stats()
        self.path_label.setText(stats["path"])
        top = ", ".join(
            f"{e['name']} ({e['size_label']})" for e in stats["entries"][:12]
        )
        more = "" if len(stats["entries"]) <= 12 else f" 等共 {stats['child_count']} 项"
        self.size_label.setText(
            f"约 {stats['size_label']} · {stats['file_count']} 个文件"
            + (f"\n顶层：{top}{more}" if top else "")
        )

    def _open_dir(self) -> None:
        path = data_manager.open_data_dir()
        ok = QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve())))
        if not ok:
            QMessageBox.warning(self, "无法打开", f"系统未能打开目录：\n{path}")

    def _export(self) -> None:
        suggested = str(
            Path.home() / "Desktop" / data_manager.default_backup_filename()
        )
        # Desktop 可能不存在，回退 home
        if not Path(suggested).parent.is_dir():
            suggested = str(Path.home() / data_manager.default_backup_filename())

        dest, _ = QFileDialog.getSaveFileName(
            self,
            "导出 PersonAI 备份",
            suggested,
            "Zip 档案 (*.zip)",
        )
        if not dest:
            return
        try:
            out = data_manager.export_backup(
                dest,
                include_local_models=self.chk_models.isChecked(),
                include_logs=self.chk_logs.isChecked(),
                include_tts_cache=self.chk_tts.isChecked(),
            )
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "导出失败", str(e))
            return
        InfoBar.success(
            "备份已导出",
            str(out),
            parent=self,
            position=InfoBarPosition.TOP,
            duration=4000,
        )
        self.refresh()

    def _clear(self) -> None:
        if (
            QMessageBox.question(
                self,
                "清空运行时数据",
                "确定删除记忆、任务、感知快照、成员列表等运行时数据？\n\n"
                "默认会保留：知识包 packs、模型 API 配置、应用配置、"
                "本地下载的语音/Live2D 模型。\n\n此操作不可撤销。",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        # 二次确认，防止误触
        if (
            QMessageBox.warning(
                self,
                "再次确认",
                "真的要清空吗？长期记忆与任务结果将丢失。",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        try:
            result = data_manager.clear_runtime_data()
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "清空失败", str(e))
            return
        deleted = result.get("deleted") or []
        errors = result.get("errors") or []
        if errors:
            QMessageBox.warning(
                self,
                "部分失败",
                f"已删除：{', '.join(deleted) or '（无）'}\n"
                f"失败：{'; '.join(errors)}",
            )
        else:
            InfoBar.success(
                "已清空运行时数据",
                f"删除 {len(deleted)} 项",
                parent=self,
                position=InfoBarPosition.TOP,
            )
        self.refresh()
