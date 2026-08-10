"""书桌巡检：周期扫 `.personai/desk/`，把新便签变成任务并自动开工。

心跳式主动性（借鉴 HanaAgent 的书桌巡检）：用户往书桌丢文件 = 派活，
不需要打开桌宠空间界面。流程：

    扫到新便签 → 解析(@点名/标题/正文) → 建任务卡 → 绑帮手 → 自动启动
    → 便签归档到 desk/done/ → 任务跑完(task.completed/failed 事件)把结果
      追加回归档文件

开关：app-config `deskNotes.enabled`（默认 true——丢文件本身就是明确意图），
`deskNotes.intervalSeconds` 默认 20。
"""
from __future__ import annotations

from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, QTimer, Signal

from .. import desk_notes, event_bus, task_service
from .. import members as members_store
from ..config import load_app_config
from ..log import get_logger

_log = get_logger("services.desk_watcher")

_DEFAULT_INTERVAL_S = 20


def _load_desk_config() -> tuple[bool, int]:
    cfg = load_app_config().get("deskNotes")
    if not isinstance(cfg, dict):
        cfg = {}
    enabled = bool(cfg.get("enabled", True))
    try:
        interval = int(cfg.get("intervalSeconds") or _DEFAULT_INTERVAL_S)
    except (TypeError, ValueError):
        interval = _DEFAULT_INTERVAL_S
    return enabled, max(5, min(interval, 600))


class DeskWatcherService(QObject):
    """书桌笺巡检。start() 后每 interval 秒扫一次；stop() 收尾。"""

    # 事件总线的回调可能来自工作线程；经信号弹回主线程再写文件/发日志
    _task_finished = Signal(str, str, bool)  # (task_id, result, ok)

    def __init__(self, workspace_manager: Any, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._workspace = workspace_manager
        self._timer: Optional[QTimer] = None
        self._unsubscribe: Optional[Callable[[], None]] = None
        self._task_finished.connect(self._on_task_finished)

    # ── 生命周期 ──

    def start(self) -> None:
        enabled, interval_s = _load_desk_config()
        desk = desk_notes.get_desk_dir()
        self._ensure_readme(desk)
        # 定时器始终启动,enabled 在每轮 _tick 重查:
        # 用户在设置页开/关书桌笺立即生效,不必重启应用(间隔改动仍需重启)
        _log.info(
            "书桌笺巡检启动：%s（每 %d 秒，当前%s）",
            desk,
            interval_s,
            "开启" if enabled else "关闭",
        )
        self._unsubscribe = event_bus.subscribe(
            self._on_bus_event,
            event_types={"task.completed", "task.failed"},
        )
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(interval_s * 1000)
        self._tick()  # 启动即扫一次，别让已放好的便签干等

    def stop(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        if self._unsubscribe is not None:
            try:
                self._unsubscribe()
            except Exception:  # noqa: BLE001
                pass
            self._unsubscribe = None

    @staticmethod
    def _ensure_readme(desk: Any) -> None:
        """首次使用时放一份用法说明（README 不会被当成便签）。"""
        readme = desk / "README.md"
        if readme.exists():
            return
        try:
            readme.write_text(
                "# 书桌\n\n"
                "往这个文件夹丢一张 .md / .txt 便签，桌宠帮手会自动认领并开工：\n\n"
                "```\n"
                "@调研帮手          ← 可选：第一行 @名字 点名（多个 @ = 多人协作）\n"
                "# 查一下 XX 的资料  ← 可选：# 标题；不写就取第一行/文件名\n"
                "正文随便写，整个文件都会交给帮手。\n"
                "```\n\n"
                "便签被认领后会挪进 done/，任务跑完结果直接追加在文件末尾。\n"
                "这份 README 不会被当成便签。\n",
                "utf-8",
            )
        except OSError:
            pass  # 写不了说明不影响巡检

    # ── 巡检 ──

    def _tick(self) -> None:
        try:
            enabled, _interval = _load_desk_config()
            if not enabled:
                return  # 设置页关掉后立即停摆(定时器仍在,重新打开即恢复)
            desk = desk_notes.get_desk_dir()
            state = desk_notes.load_state()
            # 归档即挪出书桌根目录,故无需「已处理名单」——同名新便签是新任务。
            # min_age 防抓到还在拷贝/编辑中的半截文件。
            for note in desk_notes.scan_new_notes(desk, set(), min_age_seconds=2.0):
                self.process_note(note, state=state)
        except Exception:  # noqa: BLE001 — 巡检崩了只该丢这一轮，不该停心跳
            _log.warning("书桌巡检异常，跳过本轮", exc_info=True)

    def process_note(self, note_path: Any, *, state: Optional[dict] = None) -> Optional[dict]:
        """一张便签 → 任务卡 + 绑帮手 + 自动开工 + 归档。返回创建的任务。"""
        try:
            text = note_path.read_text("utf-8", errors="replace")
        except OSError as e:
            _log.warning("读便签失败 %s: %s", note_path.name, e)
            return None
        if not text.strip():
            return None  # 空文件可能还在写入，下一轮再看

        parsed = desk_notes.parse_note(text, note_path.name)
        members = members_store.list_members()
        member_ids = desk_notes.resolve_members(parsed["member_names"], members)
        if not member_ids:
            _log.warning("没有可用帮手，便签 %s 暂不处理", note_path.name)
            return None

        task = task_service.create_task(
            parsed["title"],
            parsed["desc"],
            source="desk",
        )
        task_id = str(task.get("id") or "")
        for member_id in member_ids:
            self._workspace.attach_member_to_task(member_id, task_id)

        started = bool(self._workspace.start_canvas_task(task_id))
        # 先归档再落状态：归档失败时宁可下一轮重扫，也不能留下悬空映射
        desk = desk_notes.get_desk_dir()
        archived = desk_notes.archive_note(desk, note_path)
        st = state if state is not None else desk_notes.load_state()
        desk_notes.record_note_task(st, task_id=task_id, archived_name=archived.name)
        desk_notes.save_state(st)

        _log.info(
            "便签 %s → 任务 %s（帮手 %d 人，%s）",
            note_path.name,
            task_id,
            len(member_ids),
            "已开工" if started else "未能自动启动,已留在任务列表",
        )
        return task

    # ── 结果回填 ──

    def _on_bus_event(self, event: Any) -> None:
        """事件总线回调（可能在任意线程）：只解包，写文件弹回主线程。

        event 是 event_bus 的普通 dict：{"type", "payload", ...}。
        """
        try:
            if not isinstance(event, dict):
                return
            payload = event.get("payload")
            task = payload.get("task") if isinstance(payload, dict) else None
            if not isinstance(task, dict):
                return
            task_id = str(task.get("id") or "")
            if not task_id:
                return
            ok = str(event.get("type") or "") == "task.completed"
            result = str(task.get("result") or "")
            self._task_finished.emit(task_id, result, ok)
        except Exception:  # noqa: BLE001
            _log.warning("处理任务完成事件失败", exc_info=True)

    def _on_task_finished(self, task_id: str, result: str, ok: bool) -> None:
        state = desk_notes.load_state()
        archived_name = desk_notes.pop_note_for_task(state, task_id)
        if archived_name is None:
            return  # 不是书桌来源的任务
        desk_notes.save_state(state)
        archived = desk_notes.get_desk_dir() / desk_notes.DONE_DIR_NAME / archived_name
        if desk_notes.append_result(archived, result, ok=ok):
            _log.info("任务 %s 结果已写回便签 %s", task_id, archived_name)
