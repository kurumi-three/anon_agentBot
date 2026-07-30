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


def run() -> int:
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)  # 有托盘，关窗不退出
    ensure_personai_dir()

    pet = PetWindow()
    pet.show()

    code_watcher = CodeWatcherService(on_changes=_on_code_changes)

    # 屏幕感知：后台线程截图 + vision 模型生成画面摘要，写 vision-context.json，
    # 由 context_provider 注入提示词。默认关闭，在「模型设置 → 屏幕感知」开启。
    vision_watcher = VisionWatcherService()

    # 桌宠空间的能力协作运行管理；主桌宠仍然只有上面的 PetWindow 一个。
    workspace_manager = WorkspaceManager()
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

    code_watcher.start()
    vision_watcher.start()
    try:
        agent_api.start()
    except Exception as exc:  # noqa: BLE001
        # 网络服务永远是可选能力，异常不能阻止桌宠主进程启动。
        _log.error("Agent API start skipped (%s)", type(exc).__name__)
    app.aboutToQuit.connect(code_watcher.stop)
    app.aboutToQuit.connect(vision_watcher.stop)
    app.aboutToQuit.connect(workspace_manager.shutdown)
    app.aboutToQuit.connect(agent_api.stop)

    # 反作弊：命中内核级反作弊游戏时隐藏桌宠（封号防护），解除时恢复。
    # 主桌宠 + 所有帮手桌宠都一起躲。
    def on_anti_cheat(active: bool, match) -> None:
        if active and match is not None:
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
            # 反作弊期间暂停截图：既防误判截到游戏画面被封号，也是隐私门。
            vision_watcher.set_paused(True)
        else:
            _log.info("反作弊解除，恢复桌宠")
            # 解除后清掉强制标志，下次进游戏仍可正常躲
            if hasattr(pet, "_force_visible"):
                pet._force_visible = False
            pet.show()
            workspace_manager.show_all()
            vision_watcher.set_paused(False)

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
