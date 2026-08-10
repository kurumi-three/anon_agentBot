"""PersonAI 桌宠应用入口组装。"""
from __future__ import annotations

from PySide6.QtWidgets import QApplication

from .config import ensure_personai_dir
from .services.code_watcher_service import CodeWatcherService
from .services.agent_api_service import get_agent_api_service
from .services.env_awareness_service import EnvAwarenessService
from .services.vision_watcher_service import VisionWatcherService
from .tray import TrayController
from .window_pet import PetWindow
from .workspace_manager import WorkspaceManager

from .log import get_logger

_log = get_logger("app")


def _on_code_changes(changes) -> None:
    """文件变更回调——同进程实时拿到，不必轮询 code-context.json。"""
    paths = ", ".join(c.rel_path for c in changes[:5])
    _log.info(f"{len(changes)} changed: {paths}")


def acquire_instance_lock(data_dir):
    """拿单实例锁;成功返回锁对象(调用方须保持其存活),被占用返回 None。

    双开的两个实例会互写同一批 JSON:整读整写互相覆盖对方更新、固定名
    .tmp 原子写互踩。QLockFile 在持锁进程死亡后自动识别陈旧锁,崩溃不留死锁。
    """
    from PySide6.QtCore import QLockFile

    lock = QLockFile(str(data_dir / "instance.lock"))
    # 只按持锁进程是否存活判定陈旧,不按时间——桌宠一跑就是几天
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        return None
    return lock


def run() -> int:
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)  # 有托盘，关窗不退出
    data_dir = ensure_personai_dir()

    instance_lock = acquire_instance_lock(data_dir)
    if instance_lock is None:
        _log.info("已有实例在运行,本实例退出")
        from PySide6.QtWidgets import QMessageBox

        QMessageBox.information(
            None,
            "PersonAI",
            "PersonAI 已经在运行了——在系统托盘里找它吧。",
        )
        return 0

    pet = PetWindow()
    pet.show()

    code_watcher = CodeWatcherService(on_changes=_on_code_changes)

    # 屏幕感知：后台线程截图 + vision 模型生成画面摘要，写 vision-context.json，
    # 由 context_provider 注入提示词。默认关闭，在「模型设置 → 屏幕感知」开启。
    vision_watcher = VisionWatcherService()

    # 桌宠空间的能力协作运行管理；主桌宠仍然只有上面的 PetWindow 一个。
    workspace_manager = WorkspaceManager()
    # 书桌笺巡检：往 .personai/desk/ 丢便签 = 派活（自动建任务卡并开工）。
    from .services.desk_watcher_service import DeskWatcherService

    desk_watcher = DeskWatcherService(workspace_manager)
    # 桌宠互聊：空闲时两个帮手自发闲聊几句（像素办公室里演出，不落决策卡）。
    from .services.pet_chat_service import PetChatService

    pet_chat = PetChatService(workspace_manager)
    # 定时任务：到点发通知 / 写日记 / 建任务卡（触发与动作解耦）。
    from .services.scheduler_service import SchedulerService

    scheduler = SchedulerService(workspace_manager, pet=pet)
    # 可选的本机/局域网 Agent API 与桌宠共用同一个进程内 AgentHost。
    # 默认关闭；启用后由独立 daemon 线程运行 Uvicorn，不占用 Qt 主线程。
    agent_api = get_agent_api_service()

    # 托盘的「项目」窗切换活跃项目后，重启 watcher 去监听新项目；
    # 「模型设置」改了屏幕感知配置后，重启 vision_watcher 让其立即生效。
    tray = TrayController(
        pet,
        on_workspace_changed=code_watcher.restart,
        workspace_manager=workspace_manager,
        on_vision_changed=vision_watcher.restart,
    )
    tray.quit_requested.connect(app.quit)
    tray.quit_requested.connect(agent_api.stop)
    app.aboutToQuit.connect(tray.shutdown)

    # 系统通知走托盘气泡：登记后 notification_service.notify() 全局可用。
    from .services import notification_service

    notification_service.register_tray(tray)

    code_watcher.start()
    vision_watcher.start()
    desk_watcher.start()
    pet_chat.start()
    scheduler.start()
    try:
        agent_api.start()
    except Exception as exc:  # noqa: BLE001
        # 网络服务永远是可选能力，异常不能阻止桌宠主进程启动。
        _log.error("Agent API start skipped (%s)", type(exc).__name__)
    app.aboutToQuit.connect(code_watcher.stop)
    app.aboutToQuit.connect(vision_watcher.stop)
    app.aboutToQuit.connect(desk_watcher.stop)
    app.aboutToQuit.connect(pet_chat.stop)
    app.aboutToQuit.connect(scheduler.stop)
    app.aboutToQuit.connect(workspace_manager.shutdown)
    app.aboutToQuit.connect(agent_api.stop)

    # 反作弊：命中内核级反作弊游戏（仅进程级命中，标题命中已在服务层过滤）时
    # 暂停截图（防止游戏画面被送去 AI，隐私 + 封号双保险）。
    # 隐藏桌宠默认不再做——桌宠是 overlay，不注入不读内存，不会触发封号；
    # 想要进游戏自动躲的用户在 app-config 里开 antiCheatAutoHidePet。
    hidden_by_anti_cheat = {"value": False}

    def on_anti_cheat(active: bool, match) -> None:
        if active and match is not None:
            vision_watcher.set_paused(True)
            from .config import load_app_config

            if not bool(load_app_config().get("antiCheatAutoHidePet", False)):
                _log.info(
                    f"反作弊命中 {match.game} ({match.engine})：已暂停截图；"
                    "antiCheatAutoHidePet 未开启，桌宠保持显示"
                )
                return
            # 用户刚点过「显示桌宠」时尊重强制可见，避免连点后以为修好了又被藏掉
            if getattr(pet, "_force_visible", False):
                _log.info(
                    f"反作弊命中 {match.game} ({match.engine})，"
                    "但用户强制显示桌宠，本次不自动隐藏"
                )
            else:
                _log.info(f"反作弊命中 {match.game} ({match.engine})，隐藏桌宠")
                pet.hide()
                workspace_manager.hide_all()
                hidden_by_anti_cheat["value"] = True
        else:
            _log.info("反作弊解除，恢复截图")
            vision_watcher.set_paused(False)
            # 只把「被反作弊藏起来的」恢复；用户自己隐藏的不要擅自弹出来
            if hidden_by_anti_cheat["value"]:
                hidden_by_anti_cheat["value"] = False
                if hasattr(pet, "_force_visible"):
                    pet._force_visible = False
                pet.show()
                workspace_manager.show_all()

    env = EnvAwarenessService(on_anti_cheat=on_anti_cheat)
    env.start()
    app.aboutToQuit.connect(env.stop)

    # 主桌宠若用了 Live2D，退出时释放离屏 GL 上下文与 Cubism 框架。
    # 没用到时渲染器从未初始化，dispose 是空操作。
    from .live2d_render import Live2DRenderer

    app.aboutToQuit.connect(Live2DRenderer.instance().dispose)

    # exec 返回后不走 QApplication 的 C++ 析构:开过 QWebEngineView 时,
    # Chromium 的全局清理偶发卡死在析构阶段(exec 已正常结束、界面全没了,
    # 但进程留在后台)。aboutToQuit 各服务已停、数据全是操作时原子写,
    # 这里直接 os._exit 结束进程,不给析构卡死的机会。项目未用 atexit。
    code = app.exec()
    import os

    os._exit(int(code))
