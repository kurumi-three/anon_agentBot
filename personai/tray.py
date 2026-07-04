"""系统托盘 + 右键菜单。VPet 风格：右键托盘弹原生菜单。

聊天不再开独立窗口，而是原地展开桌宠窗（PetWindow.expand）。
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QObject, Signal
from PySide6.QtGui import QIcon, QPixmap, QPainter, QColor
from PySide6.QtWidgets import QSystemTrayIcon, QMenu

from .discussion_room import DiscussionRoomWindow
from .meeting_panel import MeetingPanel
from .settings_center import SettingsCenter
from . import workspaces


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
        self._settings_center: SettingsCenter | None = None
        self._meeting_panel: MeetingPanel | None = None
        self._discussion_window: DiscussionRoomWindow | None = None
        self._member_drawer = None
        if hasattr(pet_window, "meeting_requested"):
            pet_window.meeting_requested.connect(self._open_meeting_panel)
        self.tray = QSystemTrayIcon(_make_icon(), parent=pet_window)
        self.tray.setToolTip("PersonAI Assistant")

        menu = QMenu()
        self._mode_action = menu.addAction("桌宠模式：伴侣模式")
        self._mode_action.setEnabled(False)
        self._project_action = menu.addAction("当前项目：未设置")
        self._project_action.setEnabled(False)
        menu.addSeparator()

        self._act_chat = menu.addAction("💬 打开聊天")
        self._act_chat.triggered.connect(self._open_chat)
        act_meeting = menu.addAction("开个小会")
        act_meeting.triggered.connect(self._open_meeting_panel)
        act_workmode = menu.addAction("🖥 进入工作模式")
        act_workmode.triggered.connect(self._open_work_mode)
        act_discussion = menu.addAction("完整讨论室")
        act_discussion.triggered.connect(self._open_discussion)
        act_settings = menu.addAction("⚙ 设置")
        act_settings.triggered.connect(self._open_settings_center)
        self._act_show = menu.addAction("显示桌宠")
        self._act_show.triggered.connect(pet_window.show)
        self._act_hide = menu.addAction("隐藏桌宠")
        self._act_hide.triggered.connect(pet_window.hide)
        menu.addSeparator()
        act_quit = menu.addAction("退出")
        act_quit.triggered.connect(self.quit_requested.emit)

        self._menu = menu
        menu.aboutToShow.connect(self._refresh_menu_status)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_activated)
        self.tray.show()

    def _refresh_menu_status(self) -> None:
        mode = getattr(self._pet, "_mode", "companion")
        self._mode_action.setText("桌宠模式：工作模式" if mode == "work" else "桌宠模式：伴侣模式")

        active = workspaces.get_active()
        if active is None:
            self._project_action.setText("当前项目：未设置")
        else:
            path = active.get("path") or ""
            name = active.get("name") or Path(path).name or "未命名项目"
            suffix = "" if path and Path(path).is_dir() else "（路径不存在）"
            self._project_action.setText(f"当前项目：{name}{suffix}")

        hidden = self._pet.isHidden()
        self._act_chat.setText("💬 打开聊天" if hidden else "💬 聚焦聊天")
        self._act_show.setEnabled(hidden)
        self._act_hide.setEnabled(not hidden)

    def _on_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self._open_chat()

    def _open_chat(self) -> None:
        """对话框常驻在桌宠下方，这里只把窗口带到前台并聚焦输入。"""
        if self._pet.isHidden():
            self._pet.show()
        self._pet.focus_chat()
        self._pet.raise_()
        self._pet.activateWindow()

    def _open_settings_center(self) -> None:
        """统一设置中心：单例懒建，关窗即弃，下次打开重建拿最新数据。

        FluentWindow 本身已是正常顶层窗，不需要 _present 的 flag 操作。
        """
        if self._settings_center is None:
            self._settings_center = SettingsCenter(None)
            self._settings_center.closed.connect(self._on_center_closed)
            if self._on_vision_changed is not None:
                self._settings_center.vision_settings_changed.connect(
                    self._on_vision_changed
                )
            if self._on_workspace_changed is not None:
                self._settings_center.active_changed.connect(
                    self._on_workspace_changed
                )
        self._settings_center.show()
        self._settings_center.raise_()
        self._settings_center.activateWindow()

    def _on_center_closed(self) -> None:
        self._settings_center = None

    def _open_work_mode(self) -> None:
        """进入工作模式：打开成员抽屉 + 恢复持久化的任务卡。"""
        if self._workspace_manager is None:
            return
        self._workspace_manager.restore_task_cards()  # 幂等,重复进入不重复生成
        if self._member_drawer is None:
            from .member_drawer import MemberDrawer

            self._member_drawer = MemberDrawer(self._workspace_manager, None)
            self._member_drawer.finished.connect(self._on_drawer_closed)
        _present(self._member_drawer)

    def _on_drawer_closed(self) -> None:
        self._member_drawer = None

    def _open_meeting_panel(self) -> None:
        if self._meeting_panel is None:
            self._meeting_panel = MeetingPanel(
                self._pet,
                mode=getattr(self._pet, "_mode", "work"),
                open_details=self._open_discussion_with_topic,
            )
            if hasattr(self._pet, "show_meeting_status"):
                self._meeting_panel.status_changed.connect(self._pet.show_meeting_status)
            if hasattr(self._pet, "show_meeting_result"):
                self._meeting_panel.result_ready.connect(self._pet.show_meeting_result)
        self._meeting_panel.set_mode(getattr(self._pet, "_mode", "work"))
        self._meeting_panel.present_near(self._pet)

    def _open_discussion(self) -> None:
        self._open_discussion_with_topic("")

    def _open_discussion_with_topic(self, topic: str) -> None:
        if self._discussion_window is None:
            self._discussion_window = DiscussionRoomWindow(None)
            self._discussion_window.finished.connect(self._on_discussion_closed)
        if topic and not getattr(self._discussion_window, "_running", False):
            self._discussion_window.set_topic(topic)
        _present(self._discussion_window)

    def _on_discussion_closed(self) -> None:
        self._discussion_window = None
