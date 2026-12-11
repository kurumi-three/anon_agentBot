"""系统托盘 + 右键菜单。VPet 风格：右键托盘弹原生菜单。

聊天不再开独立窗口，而是原地展开桌宠窗（PetWindow.expand）。
"""
from __future__ import annotations

from personai.common.storage import serialized_app_config

import os
import threading
import time
from pathlib import Path

from PySide6.QtCore import Qt, QObject, Signal, QTimer, QCoreApplication, QEvent
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from personai.desktop.menu_style import (
    assistant_display_name,
    create_styled_menu,
    make_tray_icon,
    show_themed_message_box,
)
from personai.workspace import workspaces
from personai.common.log import get_logger

_log = get_logger("tray")


_TOPLEVEL_WINDOW_CHECK_MASK = (
    Qt.WindowType.WindowType_Mask
    | Qt.WindowType.WindowTitleHint
    | Qt.WindowType.WindowSystemMenuHint
    | Qt.WindowType.WindowMinimizeButtonHint
    | Qt.WindowType.WindowMaximizeButtonHint
    | Qt.WindowType.WindowCloseButtonHint
    | Qt.WindowType.WindowStaysOnTopHint
)
_TOPLEVEL_WINDOW_DESIRED_FLAGS = (
    Qt.WindowType.Window
    | Qt.WindowType.WindowTitleHint
    | Qt.WindowType.WindowSystemMenuHint
    | Qt.WindowType.WindowMinimizeButtonHint
    | Qt.WindowType.WindowMaximizeButtonHint
    | Qt.WindowType.WindowCloseButtonHint
)


def _configure_toplevel_window_flags(window) -> None:
    """仅在窗口标志尚未就绪时设置一次普通顶层窗标志。

    注意：在 Windows + QtWebEngine 下，对已创建的窗口重复调用 setWindowFlags
    会销毁并重建底层 Win32 HWND 与 D3D 交换链，造成 300~600ms 明显黑屏/卡顿。
    """
    current = window.windowFlags()
    if (current & _TOPLEVEL_WINDOW_CHECK_MASK) == _TOPLEVEL_WINDOW_DESIRED_FLAGS:
        return
    flags = (current & ~_TOPLEVEL_WINDOW_CHECK_MASK) | _TOPLEVEL_WINDOW_DESIRED_FLAGS
    window.setWindowFlags(flags)


def _present(window) -> None:
    """把配置窗作为独立顶层窗呈现：进任务栏、可被普通窗口覆盖、点任务栏即可调回。

    这些窗口都不 parent 给桌宠（桌宠是 Tool 窗、不进任务栏），否则会跟着桌宠
    一起从任务栏消失，被别的程序盖住后只能先点桌宠才能找回。
    """
    _configure_toplevel_window_flags(window)
    if window.isMinimized():
        window.showNormal()
    elif not window.isVisible():
        window.show()
    window.raise_()
    window.activateWindow()


def _make_icon(state: str = "idle") -> QIcon:
    """绘制跟随当前品牌主色与运行状态的 64x64 矢量托盘图标。"""
    return make_tray_icon(state=state)


class TrayController(QObject):
    quit_requested = Signal()
    # 通知回弹:show_message 可能被 scheduler 等后台线程调用,而
    # QSystemTrayIcon 只能在主线程碰 —— 统一经信号排队回主线程。
    _message_requested = Signal(str, str)
    _action_message_requested = Signal(str, str, object)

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
        from personai.admin.desktop import DesktopAdminBridge
        self._admin_bridge = DesktopAdminBridge(self)
        self._task_canvas = None
        if hasattr(pet_window, "meeting_requested"):
            pet_window.meeting_requested.connect(self._open_task_canvas)
        if hasattr(pet_window, "life_requested"):
            pet_window.life_requested.connect(lambda: self._open_task_canvas("life"))
        # 桌宠右键「⚙ 设置」/ 聊天框「⚙」与托盘菜单统一打开桌宠空间内的居中设置弹窗，
        # 不再弹出第二个独立的「PersonAI 管理后台」窗口。
        if hasattr(pet_window, "settings_requested"):
            pet_window.settings_requested.connect(self._open_web_admin)
        setattr(pet_window, "_quit_handler", self._request_quit)
        if hasattr(pet_window, "quit_requested"):
            pet_window.quit_requested.connect(self._request_quit)
        if hasattr(pet_window, "passthrough_changed"):
            pet_window.passthrough_changed.connect(self._on_pet_passthrough_changed)
        self.tray = QSystemTrayIcon(_make_icon("idle"), parent=pet_window)
        self.tray.setToolTip(f"{assistant_display_name()} · PersonAI")

        menu = create_styled_menu(compact=True)
        self._status_header = menu.addAction(f"● {assistant_display_name()} · 在线")
        self._status_header.setEnabled(False)
        self._project_action = menu.addAction("项目：未设置")
        self._project_action.setEnabled(False)
        self._project_action.setVisible(False)
        menu.addSeparator()

        act_meeting = menu.addAction("打开工作台")
        act_meeting.triggered.connect(self._open_task_canvas)
        self._act_pet_toggle = menu.addAction("关闭桌宠")
        self._act_pet_toggle.triggered.connect(self._toggle_pet_visibility)
        self._act_chat = menu.addAction("展开对话")
        self._act_chat.triggered.connect(self._open_chat)
        menu.addSeparator()

        self._act_passthrough = menu.addAction("鼠标穿透")
        self._act_passthrough.setCheckable(True)
        self._act_passthrough.toggled.connect(self._toggle_passthrough)
        self._act_voice = menu.addAction("语音朗读")
        self._act_voice.setCheckable(True)
        self._act_voice.toggled.connect(self._toggle_voice)
        self._act_vision = menu.addAction("屏幕感知")
        self._act_vision.setCheckable(True)
        self._act_vision.setEnabled(callable(self._on_vision_changed))
        self._act_vision.toggled.connect(self._toggle_vision)
        menu.addSeparator()

        from personai.desktop.remote_pet import RemotePetConnection

        self._remote = RemotePetConnection(self)
        self._remote_dialog = None
        self._remote.changed.connect(self._update_server_pet)
        self._remote.notice.connect(self._server_notice)
        self._remote.health_notice.connect(lambda incident: self._health_notice(incident, remote=True))
        if hasattr(pet_window, "server_status_requested"):
            pet_window.server_status_requested.connect(self._open_server_pet)
        server = menu.addAction("服务器桌宠…")
        server.triggered.connect(self._open_server_pet)
        act_settings = menu.addAction("设置…")
        act_settings.triggered.connect(self._open_web_admin)
        act_quit = menu.addAction("退出")
        act_quit.triggered.connect(self._request_quit)

        self._menu = menu
        menu.aboutToShow.connect(self._refresh_menu_status)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_activated)
        self._message_action = None
        self._message_requested.connect(self._show_message_main)
        self._action_message_requested.connect(self._show_action_message_main)
        self.tray.messageClicked.connect(self._open_message_action)
        self._health_timer = QTimer(self)
        self._health_timer.setInterval(5000)
        self.tray.show()
        self._remote.restore()

    def watch_health(self, monitor):
        from personai.common.health import IncidentCursor

        cursor = IncidentCursor()

        def refresh():
            for incident in cursor.consume(monitor.snapshot()):
                self._health_notice(incident)

        self._health_timer.timeout.connect(refresh)
        self._health_timer.start()

    def _health_notice(self, incident, *, remote=False):
        from personai.services.notification_service import notify

        title = ("服务器 · " if remote else "本机 · ") + incident["title"]
        resolved = incident["state"] == "resolved"
        body = "服务已恢复" if resolved else incident["message"]
        page = incident["actionPage"]
        epoch = self._remote._epoch

        def action():
            if remote:
                if self._remote._epoch != epoch:
                    return
                if page == "server-connection" or not self._remote.open_health_page(page):
                    self._open_server_pet()
            else:
                self._open_settings(page)

        notify(title, body, action=action)

    def show_action_message(self, title, body, action):
        self._action_message_requested.emit(title, body, action)

    def _show_action_message_main(self, title, body, action):
        self._show_message_main(title, body)
        self._message_action = action

    def _open_message_action(self):
        action, self._message_action = self._message_action, None
        if callable(action) and not getattr(self, "_did_shutdown", False):
            action()

    def _open_server_pet(self):
        from personai.desktop.remote_pet_dialog import RemotePetDialog

        if self._remote_dialog is None:
            self._remote_dialog = RemotePetDialog(self._remote, self._pet)
        self._remote_dialog.show()
        self._remote_dialog.raise_()
        self._remote_dialog.activateWindow()

    def _server_label(self) -> str:
        c = self._remote
        if not c.base:
            return ""
        if not c.online:
            return c.status
        s = c.snapshot
        return f"{s['name']} · {s['label']} · {s['moodLabel']}"

    def _update_server_pet(self):
        c = self._remote
        self._pet.set_server_status(c.snapshot.get("state", "") if c.online else "", self._server_label())
        self.refresh_tray_icon()

    def _server_notice(self, text):
        self._pet.show_server_notice(text)
        if self._pet.isHidden() or self._pet.chat.isVisible():
            self.show_message("服务器桌宠", text)

    def show_message(self, title: str, body: str = "") -> None:
        """系统通知（notification_service 通过它发；托盘不可用时静默）。

        线程安全:任意线程可调,实际的 showMessage 经信号回主线程执行。
        """
        self._message_requested.emit(str(title or ""), str(body or ""))

    def _show_message_main(self, title: str, body: str) -> None:
        self._message_action = None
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
        return show_themed_message_box(title, message, confirm=True)

    @staticmethod
    def _tray_warning(title: str, message: str) -> None:
        show_themed_message_box(title, message, warning=True)

    def refresh_tray_icon(self) -> None:
        hidden = self._pet.isHidden()
        passthrough = bool(getattr(self._pet, "click_passthrough", False))
        busy = bool(getattr(getattr(self._pet, "chat", None), "_busy", False)) or bool(
            getattr(self._workspace_manager, "has_running_tasks", lambda: False)()
        )
        if self._remote.base:
            busy = self._remote.online and self._remote.snapshot.get("state") in {"working", "waiting"}
        state = "hidden" if hidden else "passthrough" if passthrough else "busy" if busy else "idle"
        self.tray.setIcon(_make_icon(state))
        pet_name = assistant_display_name()
        state_label = {
            "hidden": "已隐藏",
            "passthrough": "穿透中",
            "busy": "思考中",
            "idle": "在线",
        }[state]
        if self._remote.base:
            state_label = self._server_label()
            pet_name = "服务器"
        self.tray.setToolTip(f"{pet_name} · {state_label}")
        if hasattr(self, "_status_header"):
            self._status_header.setText(f"● {pet_name} · {state_label}")

    def _on_pet_passthrough_changed(self, enabled: bool) -> None:
        self._act_passthrough.blockSignals(True)
        self._act_passthrough.setChecked(bool(enabled))
        self._act_passthrough.blockSignals(False)
        self.refresh_tray_icon()
        if enabled:
            self.show_message("已开启鼠标穿透", "桌宠现已半透明防遮挡；左键点击系统托盘图标即可恢复互动。")

    def _toggle_passthrough(self, checked: bool) -> None:
        setter = getattr(self._pet, "set_click_passthrough", None)
        if callable(setter):
            setter(bool(checked))
        self.refresh_tray_icon()

    def _refresh_menu_status(self) -> None:
        self.refresh_tray_icon()
        active = workspaces.get_active()
        if active is None:
            self._project_action.setText("项目：未设置")
            self._project_action.setVisible(False)
        else:
            path = active.get("path") or ""
            name = active.get("name") or Path(path).name or "未命名"
            suffix = "" if path and Path(path).is_dir() else " (缺失)"
            self._project_action.setText(f"项目：{name}{suffix}")
            self._project_action.setVisible(True)

        hidden = self._pet.isHidden()
        self._act_pet_toggle.setText("打开桌宠" if hidden else "关闭桌宠")
        self._act_chat.setVisible(not hidden)
        self._act_passthrough.setVisible(not hidden)

        self._act_passthrough.blockSignals(True)
        self._act_passthrough.setChecked(bool(getattr(self._pet, "click_passthrough", False)))
        self._act_passthrough.blockSignals(False)

        from personai.config import load_app_config

        self._act_voice.blockSignals(True)
        self._act_voice.setChecked(bool(load_app_config().get("voiceEnabled", True)))
        self._act_voice.blockSignals(False)

        from personai.common.settings_store import load_vision_settings

        enabled = bool(load_vision_settings().get("enabled", False))
        self._act_vision.blockSignals(True)
        self._act_vision.setChecked(enabled)
        self._act_vision.setText("屏幕感知")
        self._act_vision.blockSignals(False)

    def _toggle_vision(self, checked: bool) -> None:
        from personai.common.settings_store import save_vision_settings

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

    def _toggle_live2d(self, checked: bool) -> None:
        from personai.desktop import live2d_library

        try:
            live2d_library.set_render_enabled(bool(checked))
        except Exception as exc:  # noqa: BLE001
            self._tray_warning("Live2D 渲染开关切换失败", str(exc))
        finally:
            self._refresh_menu_status()

    @serialized_app_config
    def _toggle_voice(self, checked: bool) -> None:
        from personai.config import load_app_config
        from personai.common.settings_store import save_app_config

        cfg = load_app_config()
        cfg["voiceEnabled"] = checked
        try:
            save_app_config(cfg)  # 原子写
        except Exception:  # noqa: BLE001
            pass

    def _on_activated(self, reason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            from personai.config import is_companion_live2d_enabled
            if not getattr(self._pet, "click_passthrough", False) and (
                not is_companion_live2d_enabled() or (self._pet.isHidden() and not self._pet.has_loaded_model)
            ):
                self._open_task_canvas()
                return
            self._open_chat()

    def _toggle_pet_visibility(self) -> None:
        if self._pet.isHidden():
            self._show_pet()
        else:
            self._hide_pet()

    def _show_pet(self) -> None:
        """显示桌宠；若关闭了 Live2D 渲染则先自动恢复，若开启了鼠标穿透则自动解除。"""
        from personai.config import is_companion_live2d_enabled
        if not is_companion_live2d_enabled():
            from personai.desktop import live2d_library
            live2d_library.set_render_enabled(True)
        if getattr(self._pet, "click_passthrough", False):
            setter = getattr(self._pet, "set_click_passthrough", None)
            if callable(setter):
                setter(False)
        ensure = getattr(self._pet, "ensure_visible", None)
        if callable(ensure):
            ensure()
        else:
            self._pet.show()
            self._pet.raise_()
        self.refresh_tray_icon()

    def _hide_pet(self) -> None:
        hide = getattr(self._pet, "request_hide", None)
        if callable(hide):
            hide()
        else:
            self._pet.hide()
        self.refresh_tray_icon()

    def _open_chat(self) -> None:
        """托盘图标双击：把桌宠带到前台并展开聊天（菜单里不再单列，桌宠右键有同款）。"""
        self._show_pet()
        self._pet.focus_chat()
        self._pet.raise_()
        self._pet.activateWindow()

    def _ensure_task_canvas(self):
        if self._workspace_manager is None:
            return None
        canvas = self._task_canvas
        # 关闭过的画布在 closeEvent 里拆掉了 WebEngine(view=None),
        # 复用只会弹出一个空壳窗——丢弃重建,让前端完整重新加载。
        if canvas is not None and getattr(canvas, "view", None) is None:
            canvas.deleteLater()
            self._task_canvas = canvas = None
        if canvas is None:
            from personai.desktop.task_window import TaskCanvasWindow

            canvas = TaskCanvasWindow(self._workspace_manager, None)
            self._task_canvas = canvas
            canvas.admin_requested.connect(self._open_settings)
            destroyed = getattr(canvas, "destroyed", None)
            if destroyed is not None:
                destroyed.connect(
                    lambda _obj=None, owned=canvas: self._forget_task_canvas(owned)
                )
        return canvas

    def _open_settings(self, page: str = "general") -> None:
        """唤醒桌宠空间并打开内嵌居中设置弹窗。"""
        target = str(page or "general").strip() or "general"
        canvas = self._ensure_task_canvas()
        if canvas is None:
            return
        show_settings = getattr(canvas, "show_settings", None)
        if callable(show_settings):
            show_settings(target)
        _present(canvas)

    def prewarm_task_canvas(self) -> None:
        """空闲后台静默初始化桌宠空间 WebEngine（不弹窗），消除首次点『设置/工作台』的冷启动卡顿。"""
        if self._workspace_manager is None or self._task_canvas is not None:
            return
        try:
            canvas = self._ensure_task_canvas()
            if canvas is None:
                return
            _configure_toplevel_window_flags(canvas)
            canvas.hide()
            if getattr(canvas, "bridge", None) is not None:
                canvas.bridge.set_snapshot_active(False)
        except Exception:  # noqa: BLE001
            pass

    def _open_web_admin(self, page: object = None) -> None:
        """兼容入口（托盘菜单 / 桌宠右键 / 首次启动引导）：统一汇入桌宠空间设置弹窗。"""
        target = page if isinstance(page, str) and page.strip() else "general"
        self._open_settings(target)

    def _open_task_canvas(self, page: object = None) -> None:
        """打开桌宠空间。"""
        canvas = self._ensure_task_canvas()
        if canvas is None:
            return
        show_workspace = getattr(canvas, "show_workspace", None)
        if callable(show_workspace):
            target = page if isinstance(page, str) and page.strip() else ""
            show_workspace(target)
        _present(canvas)

    def _forget_task_canvas(self, canvas) -> None:
        """Only clear the exact window that was destroyed.

        An old window can finish deleteLater after a replacement was created;
        it must not erase the new cached instance.
        """
        if self._task_canvas is canvas:
            self._task_canvas = None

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
        self._health_timer.stop()
        self._message_action = None
        self._remote.stop()
        if self._remote_dialog is not None:
            self._remote_dialog.close()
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
        self._admin_bridge.close()
        for window in windows:
            if window is not None:
                window.close()

        # 让上面 close/teardown 里排的 deleteLater 在事件循环收尾前真正执行。
        app = QApplication.instance()
        if app is not None:
            app.processEvents()

        self.tray.hide()
