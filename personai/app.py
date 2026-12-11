"""PersonAI 桌宠应用入口组装。"""
from __future__ import annotations

from .config import ensure_personai_dir
from personai.common.lifecycle import ApplicationLifecycle
from personai.desktop.qt_runtime import configure_application, prepare_qt_application
from .services.code_watcher_service import CodeWatcherService
from .services.agent_api_service import get_agent_api_service
from .services.env_awareness_service import EnvAwarenessService
from .services.vision_watcher_service import VisionWatcherService
from personai.desktop.tray import TrayController
from personai.desktop.pet_window import PetWindow
from personai.desktop.workspace_manager import WorkspaceManager

from personai.common.log import get_logger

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


def _app_info_dialog(title: str, message: str) -> None:
    """使用与主题同步的现代圆角消息弹窗。"""
    from personai.desktop.menu_style import show_themed_message_box

    show_themed_message_box(title, message)


def run() -> int:
    prepare_qt_application()
    from PySide6.QtWidgets import QApplication

    # 第一行就写清楚跑的是哪份代码。反复出现过「改完让用户重启,用户说还是
    # 不行」,而实际上跑的是没重启的旧进程——日志里没东西能区分这两种情况。
    from personai.common.build_info import build_fingerprint

    _log.info("PersonAI 启动：%s", build_fingerprint())

    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)  # 有托盘，关窗不退出
    data_dir = ensure_personai_dir()

    instance_lock = acquire_instance_lock(data_dir)
    if instance_lock is None:
        _log.info("已有实例在运行,本实例退出")
        from PySide6.QtWidgets import QMessageBox

        _app_info_dialog("PersonAI", "PersonAI 已经在运行了——在系统托盘里找它吧。")
        return 0

    from .backups.restore import apply_pending_restore
    try:
        restored = apply_pending_restore()
        if restored.get("state") == "rolled_back":
            _app_info_dialog("备份恢复", restored["message"])
    except Exception:
        _log.exception("备份恢复未完成，保留现场并停止启动")
        _app_info_dialog("备份恢复未完成", "恢复未能完成，已停止启动以保护数据。请保留数据目录并查看日志。")
        return 1
    configure_application(app)

    # Only recover after acquiring the data-directory lock and before any
    # windows or background services can create new work.
    from personai.agent.host import assemble_agent_host
    from personai.services.plugin_host_service import get_application_plugins

    application_plugins = get_application_plugins()
    host = assemble_agent_host(application_plugins.model_service, tool_hooks=application_plugins.host.tool_hooks)
    try:
        recovery = host.recover(stale_session_status="interrupted", local_only=True)
        _log.info("会话启动恢复：标记中断 %d 场，保留待核实 %d 场",
                  len(recovery["recovered"]), len(recovery["skippedSessionIds"]))
    except Exception:
        _log.exception("会话启动恢复失败，本次停止启动以避免混入新任务")
        return 1

    from personai.common.first_run import first_run_needed

    first_run_pending = first_run_needed()
    # 首次配置也在独立 Web 管理窗口完成，避免出现两套设置模型。

    from .agent.harness import HarnessRuntime
    from .config import is_companion_live2d_enabled
    pet = PetWindow(harness=HarnessRuntime())
    if pet.has_loaded_model:
        pet.show()

    # GUI 线程卡死看门狗:桌宠是置顶窗口,主线程一卡,它盖住的那片屏幕
    # 会连带失去响应,而日志里什么都不会留下。独立线程盯心跳,超时打主线程栈。
    from personai.common.ui_watchdog import UiStallWatchdog

    ui_watchdog = UiStallWatchdog(
        # 同时盯立绘:进程活着不等于画面在动。静态占位外观没有这个快照,
        # 拿不到就只盯 GUI 线程。
        sprite_liveness=lambda: getattr(pet.sprite, "_liveness", None)
    )
    ui_watchdog.start()

    code_watcher = CodeWatcherService(on_changes=_on_code_changes)

    # 屏幕感知：后台线程截图 + vision 模型生成画面摘要，写 vision-context.json，
    # 由 context_provider 注入提示词。默认关闭，在「模型设置 → 屏幕感知」开启。
    vision_watcher = VisionWatcherService()
    from personai.common.resource_monitor import ResourceMonitor

    resource_monitor = ResourceMonitor()
    resource_monitor.start()

    # 桌宠空间的能力协作运行管理；主桌宠仍然只有上面的 PetWindow 一个。
    workspace_manager = WorkspaceManager()
    from personai.admin.workbench import set_workbench_coordinator

    set_workbench_coordinator(workspace_manager)
    # 书桌笺巡检：往 .personai/desk/ 丢便签 = 派活（自动建任务卡并开工）。
    from .services.desk_watcher_service import DeskWatcherService

    desk_watcher = DeskWatcherService(workspace_manager)
    # 定时任务：到点发通知 / 写日记 / 建任务卡（触发与动作解耦）。
    from .services.scheduler_service import SchedulerService

    scheduler = SchedulerService(workspace_manager, pet=pet)
    # 可选的本机/局域网 Agent API 与桌宠共用同一个进程内 AgentHost。
    # 默认关闭；启用后由独立 daemon 线程运行 Uvicorn，不占用 Qt 主线程。
    agent_api = get_agent_api_service()
    from .services.local_embedding_service import get_local_embedding_service
    local_embeddings = get_local_embedding_service()

    # 托盘的「项目」窗切换活跃项目后，重启 watcher 去监听新项目；
    # 「模型设置」改了屏幕感知配置后，重启 vision_watcher 让其立即生效。
    tray = TrayController(
        pet,
        on_workspace_changed=code_watcher.restart,
        workspace_manager=workspace_manager,
        on_vision_changed=vision_watcher.restart,
    )
    tray.quit_requested.connect(app.quit)

    # 系统通知走托盘气泡：登记后 notification_service.notify() 全局可用。
    from .services import notification_service

    notification_service.register_tray(tray)
    tray.watch_health(application_plugins.health)

    from personai.perception.privacy_coordinator import PrivacyCoordinator

    privacy = PrivacyCoordinator(pet=pet, vision_watcher=vision_watcher)
    env = EnvAwarenessService(on_privacy=privacy.on_privacy)
    # 主桌宠若用了 Live2D，退出时释放离屏 GL 上下文与 Cubism 框架。
    # 没用到时渲染器从未初始化，dispose 是空操作。
    from personai.desktop.live2d_render import Live2DRenderer

    lifecycle = ApplicationLifecycle()
    # 先拆可见 Qt/WebEngine，再停止所有生产新工作的服务，最后取消运行时。
    # 统一入口确保托盘退出、系统退出和测试触发都只执行一次。
    lifecycle.add("启动任务接续", host.startup_continuation.stop)
    lifecycle.add("聊天和麦克风", pet.chat.shutdown)
    lifecycle.add("桌宠语音播放", pet.shutdown_voice)
    lifecycle.add("托盘和桌宠空间", tray.shutdown)
    lifecycle.add("GUI 看门狗", ui_watchdog.stop)
    lifecycle.add("定时任务", scheduler.stop)
    lifecycle.add("书桌便签", desk_watcher.stop)
    lifecycle.add("环境感知", env.stop)
    lifecycle.add("屏幕感知", vision_watcher.stop)
    lifecycle.add("资源诊断", resource_monitor.stop)
    lifecycle.add("代码监听", code_watcher.stop)
    lifecycle.add("Agent API", agent_api.stop)
    lifecycle.add("插件入站", application_plugins.stop_ingress)
    lifecycle.add("命令作业", host.command_jobs.shutdown)
    lifecycle.add("任务运行时", workspace_manager.shutdown)
    lifecycle.add("内置服务插件", application_plugins.shutdown)
    lifecycle.add("本地向量服务", local_embeddings.stop)
    from .common.event_bus import get_event_bus
    from .plugins.manager import get_plugin_manager, shutdown_plugins
    lifecycle.add("插件进程", shutdown_plugins)
    lifecycle.add("Live2D", Live2DRenderer.instance().dispose)
    app.aboutToQuit.connect(lifecycle.shutdown)

    # 会话保留策略:后台清一次过期终态会话(agentSessionRetentionDays,
    # 默认 60 天,0=关闭)。放启动而非定时:桌宠每天至少启动一次,够用。
    def _prune_sessions_once() -> None:
        try:
            from personai.agent import sessions as agent_sessions
            from personai.common.scratch import DEFAULT_SCRATCH_RETENTION_DAYS, prune_scratch_dirs
            from .config import load_app_config

            cfg = load_app_config()
            days = int(cfg.get("agentSessionRetentionDays", 60) or 0)
            max_count = int(cfg.get("agentSessionMaxCount", 200) or 0)
            removed = agent_sessions.prune_old_sessions(keep_days=days, max_count=max_count)
            if removed:
                _log.info("会话保留策略：清理了 %d 场过期或超限终态会话", removed)
            scratch_days = int(cfg.get("scratchRetentionDays", DEFAULT_SCRATCH_RETENTION_DAYS) or 0)
            pruned_files = prune_scratch_dirs(keep_days=scratch_days)
            if pruned_files:
                _log.info("临时草稿清理：移除了 %d 个过期 scratch 文件", pruned_files)
        except Exception as exc:  # noqa: BLE001 — 清理失败绝不影响启动
            _log.warning("会话清理跳过: %s", exc)

    # ── 后台服务：全部推迟到事件循环转起来之后 ──
    # 这些 start() 原先压在 exec() 之前:watchdog 递归挂满整个项目目录、psutil
    # 探前台窗口、屏幕感知起线程,统统排在窗口第一次真正绘制之前——用户感受
    # 到的就是「打开很卡」。改成事件循环跑起来再起:桌宠先出现,能力随后到位。
    from PySide6.QtCore import QTimer

    def _start_services() -> None:
        # 首帧之前就退出了(托盘退出/秒关)时不再拉起任何后台线程
        if lifecycle.did_shutdown:
            return
        from .config import load_app_config

        cfg = load_app_config()
        # 本机桌宠默认保持零自动调用(不自启定时任务/B站冲浪/书桌巡检/断点续跑)，
        # 24 小时挂机职责交给服务端 `main.py web`；仅当显式开启 desktopBackgroundAutomation 时才在桌面端跑。
        auto_bg = bool(cfg.get("desktopBackgroundAutomation", False))
        auto_resume = bool(cfg.get("desktopAutoResumeSessions", False))
        services: list[tuple[str, object]] = [
            ("社区插件事件", lambda: get_plugin_manager().start_events(get_event_bus())),
            ("代码监听", code_watcher.start),
            # 网络服务永远是可选能力，异常不能阻止桌宠主进程启动。
            ("本地向量服务", local_embeddings.start_background),
            ("Agent API", agent_api.start),
            ("内置服务插件", application_plugins.start_background),
            ("环境感知", env.start),
        ]
        if auto_bg:
            services.extend(
                [
                    ("书桌便签", desk_watcher.start),
                    ("定时任务", scheduler.start),
                ]
            )
        if auto_resume:
            services.append(("启动任务接续", host.startup_continuation.start))
        for name, start in services:
            try:
                start()  # type: ignore[operator]
            except Exception as exc:  # noqa: BLE001
                _log.error("%s 启动跳过 (%s)", name, type(exc).__name__)
        import threading as _threading

        _threading.Thread(
            target=_prune_sessions_once, name="session-prune", daemon=True
        ).start()

    def _warm_interactive_surfaces() -> None:
        # 桌宠首帧稳定后，在空闲期静默拉起本机回环设置服务；
        # 隐藏工作台 WebEngine 默认不预热，避免开机拉起 Chromium GPU 进程与 Live2D 抢占上下文。
        if lifecycle.did_shutdown:
            return
        import threading as _threading
        from .config import load_app_config

        _threading.Thread(
            target=agent_api.warm_local_admin,
            name="warm-local-admin",
            daemon=True,
        ).start()
        if not first_run_pending and bool(load_app_config().get("desktopPrewarmWorkbench", False)):
            tray.prewarm_task_canvas()

    def _start_vision_watcher() -> None:
        # 屏幕感知第一轮就要截图 + 调 vision 模型(vision 密钥读不到时还会加载
        # 本地 OCR),单独排到最后,别和首帧、常驻听的麦克风初始化挤在一起。
        if lifecycle.did_shutdown:
            return
        vision_watcher.start()

    QTimer.singleShot(400, _start_services)
    if first_run_pending:
        QTimer.singleShot(900, tray._open_web_admin)
    elif not pet.has_loaded_model and is_companion_live2d_enabled():
        QTimer.singleShot(0, tray._open_task_canvas)
    QTimer.singleShot(1400, _warm_interactive_surfaces)
    QTimer.singleShot(2800, _start_vision_watcher)

    # exec 返回后不走 QApplication 的 C++ 析构:开过 QWebEngineView 时,
    # Chromium 的全局清理偶发卡死在析构阶段(exec 已正常结束、界面全没了,
    # 但进程留在后台)。aboutToQuit 各服务已停、数据全是操作时原子写,
    # 这里直接 os._exit 结束进程,不给析构卡死的机会。项目未用 atexit。
    code = app.exec()
    import os

    os._exit(int(code))
