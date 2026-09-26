"""Runtime diagnostics page for the settings center."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from qfluentwidgets import BodyLabel, CaptionLabel, PrimaryPushButton, PushButton, SubtitleLabel

from .diagnostics import load_runtime_diagnostics
from .log import get_logger

_log = get_logger("diagnostics_page")


def _yes_no(value: bool) -> str:
    return "是" if value else "否"


def _state_label(value: Any) -> str:
    if isinstance(value, bool):
        return _yes_no(value)
    return "未知"


def _age_label(seconds: int | None) -> str:
    if seconds is None:
        return "—"
    if seconds < 60:
        return f"{seconds} 秒前"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} 分钟前"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} 小时前"
    return f"{hours // 24} 天前"


def _join_lines(values: list[Any]) -> str:
    clean = [str(v) for v in values if str(v).strip()]
    return "\n".join(clean) if clean else "—"


def _error_text(*values: Any) -> str:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "—"


def _status_from_code(code: dict[str, Any]) -> tuple[str, str]:
    runtime = code["runtime"]
    if code.get("config_error") or runtime.get("error") or runtime.get("lastError"):
        return "错误", "danger"
    if not code["enabled"]:
        return "未启用", "muted"
    if runtime.get("running") is True:
        return "运行中", "good"
    if runtime.get("running") is False:
        return "已停止", "warning"
    return "未知", "muted"


def _status_from_vision(vision: dict[str, Any]) -> tuple[str, str]:
    runtime = vision["runtime"]
    if not vision["enabled"]:
        return "未启用", "muted"
    if runtime.get("paused") is True:
        return "暂停", "warning"
    if runtime.get("running") is True and runtime.get("nextRetryAt"):
        if runtime.get("errorCategory") in ("configuration", "authentication"):
            return "请检查模型配置", "danger"
        return "等待重试", "warning"
    if vision.get("config_error") or runtime.get("error") or runtime.get("lastError"):
        return "错误", "danger"
    if runtime.get("running") is True:
        return "运行中", "good"
    if runtime.get("running") is False:
        return "已停止", "warning"
    return "未知", "muted"


def _status_from_project(active: dict[str, Any]) -> tuple[str, str]:
    if not active["configured"]:
        return "未配置", "muted"
    if active["exists"]:
        return "可用", "good"
    return "路径不存在", "danger"


class _StatusCard(QFrame):
    """Compact status card with a colored state pill and key-value rows."""

    _PILL_STYLES = {
        "good": ("#dff6dd", "#107c10", "#9fd89f"),
        "warning": ("#fff4ce", "#8a5a00", "#f3d26a"),
        "danger": ("#fde7e9", "#a4262c", "#f1a7ad"),
        "muted": ("#f3f3f3", "#616161", "#d0d0d0"),
        "info": ("#e8f3ff", "#005a9e", "#9cc9f5"),
    }

    def __init__(self, title: str, rows: tuple[tuple[str, str], ...], parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("statusCard")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setStyleSheet(
            "QFrame#statusCard{"
            "border:1px solid rgba(128,128,128,80);"
            "border-radius:10px;"
            "background:rgba(128,128,128,14);"
            "}"
        )
        self._rows: dict[str, BodyLabel] = {}
        self._build(title, rows)

    def _build(self, title: str, rows: tuple[tuple[str, str], ...]) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        head = QHBoxLayout()
        title_label = BodyLabel(title)
        title_label.setStyleSheet("font-size:15px; font-weight:600;")
        self.state = QLabel("—")
        self.state.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.state.setMinimumHeight(24)
        self.state.setMinimumWidth(64)
        head.addWidget(title_label)
        head.addStretch(1)
        head.addWidget(self.state)
        root.addLayout(head)

        for key, label in rows:
            caption = CaptionLabel(label)
            caption.setStyleSheet("color:#777777;")
            value = BodyLabel("—")
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self._rows[key] = value
            root.addWidget(caption)
            root.addWidget(value)

        root.addStretch(1)

    def set_state(self, text: str, tone: str) -> None:
        bg, fg, border = self._PILL_STYLES.get(tone, self._PILL_STYLES["muted"])
        self.state.setText(text)
        self.state.setStyleSheet(
            f"background-color:{bg}; color:{fg}; border:1px solid {border};"
            "border-radius:12px; padding:2px 10px; font-size:12px; font-weight:bold;"
        )

    def set_row(self, key: str, value: str) -> None:
        self._rows[key].setText(value)


class DiagnosticsPage(QWidget):
    """Settings center page showing watcher runtime state."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("diagnosticsPage")
        self._cards: dict[str, _StatusCard] = {}
        self._build_ui()
        self.refresh()
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(3000)
        self._refresh_timer.timeout.connect(self.refresh)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()
        self._refresh_timer.start()

    def hideEvent(self, event) -> None:
        self._refresh_timer.stop()
        super().hideEvent(event)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 20)
        root.setSpacing(14)

        head = QHBoxLayout()
        title = SubtitleLabel("运行状态")
        head.addWidget(title)
        head.addStretch(1)
        refresh_btn = PrimaryPushButton("刷新")
        refresh_btn.clicked.connect(self.refresh)
        head.addWidget(refresh_btn)
        root.addLayout(head)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(12)

        self._cards["project"] = _StatusCard(
            "当前项目",
            (
                ("name", "项目"),
                ("path", "路径"),
                ("data_dir", "数据目录"),
            ),
        )
        self._cards["code"] = _StatusCard(
            "代码监听",
            (
                ("watch_dirs", "监听目录"),
                ("snapshot", "最近快照"),
                ("runtime", "运行态"),
                ("error", "错误"),
            ),
        )
        self._cards["vision"] = _StatusCard(
            "屏幕感知",
            (
                ("model", "模型"),
                ("interval", "间隔"),
                ("summary", "最近摘要"),
                ("runtime", "运行态"),
                ("error", "错误"),
            ),
        )

        for column, key in enumerate(("project", "code", "vision")):
            grid.addWidget(self._cards[key], 0, column)
            grid.setColumnStretch(column, 1)

        # 站点取数规则是桌宠**自己**学来的,而且会决定它往哪发请求。
        # 单独占一行:条目是变长列表,挤在三列里读不了。
        self._cards["site_rules"] = _StatusCard(
            "站点取数规则（桌宠自学）",
            (
                ("count", "已学"),
                ("rules", "明细"),
            ),
        )
        grid.addWidget(self._cards["site_rules"], 1, 0, 1, 3)
        root.addLayout(grid)

        tail = QHBoxLayout()
        tail.addStretch(1)
        self._clear_rules_btn = PushButton("清空站点规则")
        self._clear_rules_btn.clicked.connect(self._clear_site_rules)
        tail.addWidget(self._clear_rules_btn)
        root.addLayout(tail)
        root.addStretch(1)

    def _clear_site_rules(self) -> None:
        """清空自学的取数规则。

        不弹确认:规则是自动学来的,清掉之后下次抓同一个空壳页会重新探源
        学回来,不是用户手写的数据。
        """
        try:
            from .tools import site_rules

            removed = site_rules.clear_rules()
            _log.info("用户清空站点取数规则：%d 条", removed)
        except Exception as e:  # noqa: BLE001 — 诊断页不该因为这个崩
            _log.warning("清空站点规则失败: %s", e)
        self.refresh()

    def refresh(self) -> None:
        diag = load_runtime_diagnostics()
        active = diag["active_workspace"]
        code = diag["code_watcher"]
        code_context = code["context"]
        code_runtime = code["runtime"]
        vision = diag["vision_watcher"]
        vision_context = vision["context"]
        vision_runtime = vision["runtime"]

        project_state, project_tone = _status_from_project(active)
        project = self._cards["project"]
        project.set_state(project_state, project_tone)
        if active["configured"]:
            project.set_row("name", str(active["name"] or "—"))
            project.set_row("path", str(active["path"] or "—"))
        else:
            project.set_row("name", "未配置")
            project.set_row("path", "—")
        project.set_row("data_dir", diag["data_dir"])

        code_state, code_tone = _status_from_code(code)
        code_card = self._cards["code"]
        code_card.set_state(code_state, code_tone)
        code_card.set_row("watch_dirs", _join_lines(code["effective_watch_dirs"]))
        snapshot = _age_label(code_context["age_seconds"])
        project_name = code_context.get("project_name") or "—"
        changed = code_context.get("changed_files_count", 0)
        code_card.set_row("snapshot", f"{snapshot} · {project_name} · {changed} 个文件")
        code_card.set_row("runtime", f"{_state_label(code_runtime.get('running'))} · {_age_label(code_runtime['age_seconds'])}")
        code_error = _error_text(code.get("config_error"), code_runtime.get("error"), code_runtime.get("lastError"), code_context.get("error"))
        code_error_age = _age_label(code_runtime.get("last_error_age_seconds"))
        code_card.set_row("error", code_error if code_error == "—" else f"{code_error}\n{code_error_age}")

        vision_state, vision_tone = _status_from_vision(vision)
        vision_card = self._cards["vision"]
        vision_card.set_state(vision_state, vision_tone)
        interval = vision.get("interval_seconds")
        vision_card.set_row("model", vision.get("vision_provider_id") or "默认")
        vision_card.set_row("interval", f"{interval} 秒" if interval is not None else "—")
        confidence = vision_context.get("confidence")
        summary_age = _age_label(vision_context["age_seconds"])
        confidence_label = f" · 置信度 {confidence}" if confidence is not None else ""
        vision_card.set_row("summary", f"{summary_age}{confidence_label}")
        paused = "暂停" if vision_runtime.get("paused") is True else "未暂停"
        vision_card.set_row("runtime", f"{_state_label(vision_runtime.get('running'))} · {paused} · {_age_label(vision_runtime['age_seconds'])}")
        vision_error = _error_text(vision.get("config_error"), vision_runtime.get("error"), vision_runtime.get("lastError"), vision_context.get("error"))
        vision_error_age = _age_label(vision_runtime.get("last_error_age_seconds"))
        if vision_runtime.get("running") and vision_runtime.get("nextRetryAt"):
            vision_error += (
                f"\n连续失败 {vision_runtime.get('consecutiveFailures', 0)} 次；"
                f"重试间隔 {vision_runtime.get('retryDelaySeconds', 0)} 秒；"
                f"下次重试（UTC）：{vision_runtime['nextRetryAt']}"
                "\n等待期间不截图、不编码、不请求。修改并保存屏幕感知设置可重新尝试；暂停时不会重试。"
            )
        vision_card.set_row("error", vision_error if vision_error == "—" else f"{vision_error}\n{vision_error_age}")

        # 站点取数规则:失败不能拖垮整页刷新
        try:
            from .tools import site_rules

            rules = site_rules.describe_rules()
        except Exception as e:  # noqa: BLE001
            _log.warning("读取站点规则失败: %s", e)
            rules = []
        rules_card = self._cards["site_rules"]
        rules_card.set_state(
            f"{len(rules)} 条" if rules else "未学到", "info" if rules else "muted"
        )
        rules_card.set_row("count", str(len(rules)))
        rules_card.set_row("rules", _join_lines(rules))
        self._clear_rules_btn.setEnabled(bool(rules))
