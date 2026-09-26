"""系统托盘 + 右键菜单。VPet 风格：右键托盘弹原生菜单。

聊天不再开独立窗口，而是原地展开桌宠窗（PetWindow.expand）。
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from PySide6.QtCore import Qt, QObject, Signal, QTimer, QCoreApplication, QEvent
from PySide6.QtGui import QIcon, QPixmap, QPainter, QColor
from PySide6.QtWidgets import QApplication, QSystemTrayIcon, QMenu, QMessageBox

from . import workspaces
from .log import get_logger

_log = get_logger("tray")


def _present(window) -> None:
    """把配置窗作为独立顶层窗呈现：进任务栏、可被普通窗口覆盖、点任务栏即可调回。

    这些窗口都不 parent 给桌宠（桌宠是 Tool 窗、不进任务栏），否则会跟着桌宠
    一起从任务栏消失，被别的程序盖住后只能先点桌宠才能找回。
    """
    # 把窗口类型显式重置成普通 Window（出现在任务栏 / Alt-Tab）：
    # parentless 的 QDialog 默认类型是 Dialog，在 Windows 上不进任务栏；
    # 必须清掉类型掩码位再设 Window，否则配置窗被盖住后只能靠点桌宠找回。
    flags = window.windowFlags()
    flags &= ~Qt.WindowType.WindowType_Mask
    flags |= Qt.WindowType.Window
    flags |= Qt.WindowType.WindowTitleHint
    flags |= Qt.WindowType.WindowSystemMenuHint
    flags |= Qt.WindowType.WindowMinimizeButtonHint
    flags |= Qt.WindowType.WindowCloseButtonHint
    flags &= ~Qt.WindowType.WindowStaysOnTopHint
    window.setWindowFlags(flags)
    window.setWindowFlag(Qt.WindowType.WindowTitleHint, True)
    window.setWindowFlag(Qt.WindowType.WindowSystemMenuHint, True)
    window.setWindowFlag(Qt.WindowType.WindowMinimizeButtonHint, True)
    window.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, True)
    window.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, False)
    window.show()
    window.raise_()
    window.activateWindow()


def _make_icon() -> QIcon:
    """无 assets 时运行时画一个 32x32 图标给托盘。"""
    pm = QPixmap(32, 32)
    pm.fill(QColor(0, 0, 0, 0))
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor(80, 120, 200))
    p.setPen(QColor(0, 0, 0, 0))
    p.drawEllipse(2, 2, 28, 28)
    p.setPen(QColor(255, 255, 255))
    p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, "AI")
    p.end()
    return QIcon(pm)


class TrayController(QObject):
    quit_requested = Signal()
    # 通知回弹:show_message 可能被 scheduler 等后台线程调用,而
    # QSystemTrayIcon 只能在主线程碰 —— 统一经信号排队回主线程。
    _message_requested = Signal(str, str)

    def __init__(
        self,
        pet_window,
        on_workspace_changed=None,
        workspace_manager=None,
        on_vision_changed=None,
    ) -> None:
        super().__init__()
        self._pet = pet_window
        self._on_workspace_changed = on_workspace_changed
        self._on_vision_changed = on_vision_changed
        self._workspace_manager = workspace_manager
        self._settings_center = None
        self._task_canvas = None
        if hasattr(pet_window, "meeting_requested"):
            pet_window.meeting_requested.connect(self._open_task_canvas)
        if hasattr(pet_window, "tts_preview_state"):
            pet_window.tts_preview_state.connect(
                self._on_pet_tts_preview_state
            )
        self.tray = QSystemTrayIcon(_make_icon(), parent=pet_window)
        self.tray.setToolTip("PersonAI Assistant")

        menu = QMenu()
        self._project_action = menu.addAction("当前项目：未设置")
        self._project_action.setEnabled(False)
        menu.addSeparator()

        act_meeting = menu.addAction("打开桌宠空间")
        act_meeting.triggered.connect(self._open_task_canvas)
        act_settings = menu.addAction("⚙ 设置")
        act_settings.triggered.connect(self._open_settings_center)
        self._act_show = menu.addAction("显示／找回桌宠")
        self._act_show.triggered.connect(self._show_pet)
        self._act_hide = menu.addAction("隐藏桌宠")
        self._act_hide.triggered.connect(self._hide_pet)
        self._act_voice = menu.addAction("🔊 语音朗读")
        self._act_voice.setCheckable(True)
        self._act_voice.toggled.connect(self._toggle_voice)
        self._act_vision = menu.addAction("后台屏幕感知（定时截图）")
        self._act_vision.setCheckable(True)
        self._act_vision.setEnabled(callable(self._on_vision_changed))
        self._act_vision.toggled.connect(self._toggle_vision)
        menu.addSeparator()
        act_quit = menu.addAction("退出")
        act_quit.triggered.connect(self._request_quit)

        self._menu = menu
        menu.aboutToShow.connect(self._refresh_menu_status)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_activated)
        self._message_requested.connect(self._show_message_main)
        self.tray.show()

    def show_message(self, title: str, body: str = "") -> None:
        """系统通知（notification_service 通过它发；托盘不可用时静默）。

        线程安全:任意线程可调,实际的 showMessage 经信号回主线程执行。
        """
        self._message_requested.emit(str(title or ""), str(body or ""))

    def _show_message_main(self, title: str, body: str) -> None:
        if not QSystemTrayIcon.supportsMessages():
            return
        self.tray.showMessage(
            title or "PersonAI",
            body or "",
            QSystemTrayIcon.MessageIcon.Information,
            6000,
        )

    @staticmethod
    def _tray_confirm(title: str, message: str) -> bool:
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

    @staticmethod
    def _tray_warning(title: str, message: str) -> None:
        """手动构造 QMessageBox.warning 替代，避免深色主题下文字不可见。"""
        dialog = QMessageBox()
        dialog.setWindowTitle(title)
        dialog.setIcon(QMessageBox.Icon.Warning)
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

    def _refresh_menu_status(self) -> None:
        active = workspaces.get_active()
        if active is None:
            self._project_action.setText("当前项目：未设置")
        else:
            path = active.get("path") or ""
            name = active.get("name") or Path(path).name or "未命名项目"
            suffix = "" if path and Path(path).is_dir() else "（路径不存在）"
            self._project_action.setText(f"当前项目：{name}{suffix}")

        hidden = self._pet.isHidden()
        # Qt 的 isHidden() 只反映 hide() 状态；窗口可能仍是 visible，
        # 但被全屏程序遮住、最小化或移到另一块屏幕。找回入口必须始终可用。
        self._act_show.setEnabled(True)
        self._act_show.setText("显示／找回桌宠" if not hidden else "显示桌宠")
        self._act_hide.setEnabled(not hidden)

        from .config import load_app_config

        self._act_voice.blockSignals(True)
        self._act_voice.setChecked(bool(load_app_config().get("voiceEnabled", True)))
        self._act_voice.blockSignals(False)

        from .settings_store import load_vision_settings

        enabled = bool(load_vision_settings().get("enabled", False))
        self._act_vision.blockSignals(True)
        self._act_vision.setChecked(enabled)
        self._act_vision.setText(
            "关闭后台屏幕感知（已启用定时截图）" if enabled
            else "开启后台屏幕感知（当前已关闭）"
        )
        self._act_vision.blockSignals(False)

    def _toggle_vision(self, checked: bool) -> None:
        from .settings_store import save_vision_settings

        if not callable(self._on_vision_changed):
            self._refresh_menu_status()
            return
        if checked:
            if not self._tray_confirm(
                "开启后台屏幕感知？",
                "开启后会定时截取屏幕。画面变化达到阈值时，截图会发送给配置的视觉模型服务商分析；"
                "没有可用模型时可能使用本地 OCR。此循环保存文字摘要，不逐帧保存截图。\n\n"
                "关闭后停止后续采集，已经发出的请求无法撤回。是否开启？",
            ):
                self._refresh_menu_status()
                return
        try:
            save_vision_settings({"enabled": bool(checked)})
            self._on_vision_changed()
        except Exception as e:  # noqa: BLE001
            self._tray_warning("屏幕感知切换失败", str(e))
        finally:
            self._refresh_menu_status()

    def _toggle_voice(self, checked: bool) -> None:
        from .config import load_app_config
        from .settings_store import save_app_config

        cfg = load_app_config()
        cfg["voiceEnabled"] = checked
        try:
            save_app_config(cfg)  # 原子写
        except Exception:  # noqa: BLE001
            pass

    def _on_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self._open_chat()

    def _show_pet(self) -> None:
        """显示桌宠；若被拖出屏幕则复位右下角。"""
        ensure = getattr(self._pet, "ensure_visible", None)
        if callable(ensure):
            ensure()
        else:
            self._pet.show()
            self._pet.raise_()

    def _hide_pet(self) -> None:
        hide = getattr(self._pet, "request_hide", None)
        if callable(hide):
            hide()
        else:
            self._pet.hide()

    def _open_chat(self) -> None:
        """托盘图标双击：把桌宠带到前台并展开聊天（菜单里不再单列，桌宠右键有同款）。"""
        self._show_pet()
        self._pet.focus_chat()
        self._pet.raise_()
        self._pet.activateWindow()

    def _open_settings_center(self) -> None:
        """Both the tray and workspace sidebar open the same settings pages."""
        if self._workspace_manager is not None:
            self._open_task_canvas()
            self._task_canvas.show_settings("models")
            return
        # Standalone fallback for installations without a workspace manager.
        if self._settings_center is None:
            from .settings_center import SettingsCenter
            self._connect_settings_center(SettingsCenter(None))
            self._settings_center.closed.connect(self._on_center_closed)
        self._settings_center.open_page("models")
        self._settings_center.show()
        self._settings_center.raise_()
        self._settings_center.activateWindow()

    def _connect_settings_center(self, center) -> None:
        self._settings_center = center
        center.tts_preview_requested.connect(self._on_tts_preview_requested)
        center.tts_preview_cancel_requested.connect(self._on_tts_preview_cancel_requested)
        if self._on_vision_changed is not None:
            center.vision_settings_changed.connect(self._on_vision_changed)
        if self._on_workspace_changed is not None:
            center.active_changed.connect(self._on_workspace_changed)
        center.appearance_changed.connect(self._on_appearance_changed)

    def _on_tts_preview_requested(
        self,
        request_id: str,
        text: str,
        config: object,
    ) -> None:
        preview = getattr(self._pet, "preview_voice", None)
        if not callable(preview) or not isinstance(config, dict):
            self._on_pet_tts_preview_state(
                request_id,
                "failed",
                "当前桌宠不支持语音试听。",
            )
            return
        self._show_pet()
        preview(request_id, text, config)

    def _on_tts_preview_cancel_requested(self, request_id: str) -> None:
        cancel = getattr(self._pet, "cancel_voice_preview", None)
        if callable(cancel):
            cancel(request_id)
            return
        self._on_pet_tts_preview_state(
            request_id,
            "cancelled",
            "试听已经结束。",
        )

    def _on_pet_tts_preview_state(
        self,
        request_id: str,
        state: str,
        message: str,
    ) -> None:
        center = self._settings_center
        if center is not None:
            center.set_tts_preview_state(request_id, state, message)

    def _on_center_closed(self) -> None:
        self._settings_center = None

    def _on_appearance_changed(self, preset_id: str, mode: str) -> None:
        """设置中心换了外观 → 让桌宠空间重推快照，两边不必各自读盘。

        窗口可能还没建过，或已隐藏；两种情况都不该报错：
        没建过时下次打开自然会读到新值。
        """
        canvas = self._task_canvas
        bridge = getattr(canvas, "bridge", None) if canvas is not None else None
        publish = getattr(bridge, "_publish_snapshot_now", None)
        if callable(publish):
            try:
                publish()
            except Exception:  # noqa: BLE001
                _log.warning("外观变更后重推快照失败", exc_info=True)

    def _open_task_canvas(self) -> None:
        """打开桌宠空间。"""
        if self._workspace_manager is None:
            return
        canvas = self._task_canvas
        # 关闭过的画布在 closeEvent 里拆掉了 WebEngine(view=None),
        # 复用只会弹出一个空壳窗——丢弃重建,让前端完整重新加载。
        if canvas is not None and getattr(canvas, "view", None) is None:
            canvas.deleteLater()
            self._task_canvas = canvas = None
            self._settings_center = None
        if canvas is None:
            from .task_canvas_window import TaskCanvasWindow

            canvas = TaskCanvasWindow(self._workspace_manager, None)
            self._task_canvas = canvas
            created = getattr(canvas, "settings_created", None)
            if created is not None:
                created.connect(self._connect_settings_center)
            destroyed = getattr(canvas, "destroyed", None)
            if destroyed is not None:
                destroyed.connect(
                    lambda _obj=None, owned=canvas: self._forget_task_canvas(
                        owned
                    )
                )
        show_workspace = getattr(canvas, "show_workspace", None)
        if callable(show_workspace):
            show_workspace()
        _present(self._task_canvas)

    def _forget_task_canvas(self, canvas) -> None:
        """Only clear the exact window that was destroyed.

        An old window can finish deleteLater after a replacement was created;
        it must not erase the new cached instance.
        """
        if self._task_canvas is canvas:
            self._task_canvas = None
            self._settings_center = None

    def _request_quit(self) -> None:
        """退出入口：先趁事件循环还活着拆掉 WebEngine/窗口，再真正 quit。

        直接 app.quit() 会把拆除推迟到 aboutToQuit——那时 deleteLater 不再被
        处理、渲染进程收尾完不成，主进程退不出（表现为：桌宠空间开着时点退
        出没反应，必须先手动关窗）。shutdown 幂等，aboutToQuit 里那份保留作兜底。

        Chromium 的退出收尾要事件循环多转几拍才能走完，所以 quit 延后一点;
        另起 5 秒看门狗:若 Qt 仍卡在 WebEngine 析构上退不出来,os._exit 强退
        ——桌宠是托盘应用,「退出必须退得掉」优先级高于优雅收尾;数据全部
        走操作时原子写,强退不丢数据。
        """
        self.shutdown()
        app = QApplication.instance()
        for _ in range(3):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            if app is not None:
                app.processEvents()
        # 单次 quit 会被 WebEngine 收尾期的嵌套事件处理吞掉(离屏冒烟实测:
        # quit 后 exec 不返回,几秒后再 exit 才生效)。改成重试锤:每 250ms
        # 敲一次 exit(0),哪一击落在 Chromium 歇下来之后就成功;exec 一返回
        # 定时器随事件循环一起消亡。quit_requested 仍先发,走正常收尾链。
        QTimer.singleShot(120, self.quit_requested.emit)
        self._quit_hammer = QTimer(self)
        self._quit_hammer.setInterval(250)
        self._quit_hammer.timeout.connect(lambda: QApplication.exit(0))
        self._quit_hammer.start()

        def _force_exit_if_hung() -> None:
            time.sleep(5.0)
            # 正常退出时进程早已结束,走不到这里;走到即说明卡死了。
            os._exit(0)

        threading.Thread(target=_force_exit_if_hung, daemon=True).start()

    def shutdown(self) -> None:
        """应用退出时关闭所有由托盘持有的窗口，避免残留窗口阻止退出。"""
        if getattr(self, "_did_shutdown", False):
            return
        self._did_shutdown = True
        # stop() 会发出 TTS finished；必须先禁止聊天重新监听。
        chat = getattr(self._pet, "chat", None)
        if chat is not None:
            chat.shutdown()
        # 语音可能正在播,先停(QMediaPlayer 退出时残留会卡进程)
        voice = getattr(self._pet, "_voice", None)
        if voice:
            try:
                voice.stop()
            except Exception:  # noqa: BLE001
                pass
        # 桌宠空间用了 QWebEngineView，退出时必须先同步拆掉它的渲染进程，
        # 否则 aboutToQuit 阶段 deleteLater 不会被处理，主进程会卡住退不出。
        if self._task_canvas is not None:
            teardown = getattr(self._task_canvas, "_teardown_web", None)
            if callable(teardown):
                teardown()

        windows = [self._task_canvas]
        if self._settings_center is not None and self._settings_center.parent() is None:
            windows.append(self._settings_center)
        for window in windows:
            if window is not None:
                window.close()

        # 让上面 close/teardown 里排的 deleteLater 在事件循环收尾前真正执行。
        app = QApplication.instance()
        if app is not None:
            app.processEvents()

        self.tray.hide()
