"""成员形象统一渲染组件（用户自定义形象的展示层）。

一个 widget，按成员的 avatar 配置（kind + path）自动选渲染方式，对外接口统一：
  - placeholder  染色圆 + 首字/emoji（无图时的回退，永远可用）
  - image        静态图（png/webp/jpg…）→ QPixmap
  - gif          动图 → QMovie
  - spritesheet  帧动作表 → 复用 PetSprite 的帧采样逻辑（默认 8×9，可在 avatar.grid 覆盖）

成员形象统一走 Q 版（图片 / GIF / 动作表 / 占位）；Live2D 仅用于主桌宠，不在成员侧。
底座不带任何角色素材；形象 100% 来自用户在成员编辑里配置的本地资源。
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QElapsedTimer, QRect, QTimer
from PySide6.QtGui import QColor, QFont, QMovie, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QLabel, QWidget

# 默认 spritesheet 网格（与桌宠 Doro 一致，用户给同款表即可动）。
_DEFAULT_SHEET = {"columns": 8, "rows": 9}
_MAX_SHEET_DIMENSION = 64


def _first_glyph(name: str) -> str:
    """取名字的第一个有意义字符当占位头像文字。"""
    s = (name or "").strip()
    return s[0] if s else "?"


def _sheet_dimension(value, default: int) -> int:
    """把用户配置的行/列数压成安全范围内的整数。"""
    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    if parsed < 1:
        return default
    return min(parsed, _MAX_SHEET_DIMENSION)


def _normalize_sheet_grid(grid: Optional[dict]) -> tuple[int, int]:
    """返回 spritesheet 的 (columns, rows)，非法配置回退默认值。"""
    if not isinstance(grid, dict):
        return _DEFAULT_SHEET["columns"], _DEFAULT_SHEET["rows"]
    return (
        _sheet_dimension(grid.get("columns"), _DEFAULT_SHEET["columns"]),
        _sheet_dimension(grid.get("rows"), _DEFAULT_SHEET["rows"]),
    )


class MemberAvatar(QWidget):
    """统一成员形象。给定 member dict（含 name/tint/avatar），自渲染。"""

    def __init__(self, member: dict, size: int = 72, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._size = size
        self.setFixedSize(size, size)
        self._kind = "placeholder"
        self._tint = QColor("#8cb4ff")
        self._glyph = "?"
        self._pixmap: Optional[QPixmap] = None
        self._movie: Optional[QMovie] = None
        self._sheet: Optional[QPixmap] = None
        self._sheet_cols = _DEFAULT_SHEET["columns"]
        self._sheet_rows = _DEFAULT_SHEET["rows"]
        self._sheet_elapsed: Optional[QElapsedTimer] = None
        self._sheet_timer: Optional[QTimer] = None
        self.set_member(member)

    # —— 配置 ——

    def set_member(self, member: dict) -> None:
        """重新按成员配置加载形象。可在编辑后热更新。"""
        self._teardown_dynamic()
        self._glyph = _first_glyph(member.get("name", ""))
        tint = member.get("tint")
        self._tint = QColor(tint) if isinstance(tint, str) and QColor(tint).isValid() else QColor("#8cb4ff")

        avatar = member.get("avatar") or {}
        kind = avatar.get("kind", "placeholder")
        path = avatar.get("path", "")

        # 实际可用性兜底：路径不存在则退回占位。
        if kind in ("image", "gif", "spritesheet") and not (path and Path(path).exists()):
            kind = "placeholder"

        if kind == "image":
            self._load_image(path)
        elif kind == "gif":
            self._load_gif(path)
        elif kind == "spritesheet":
            self._load_spritesheet(path, avatar.get("grid"))
        else:
            self._kind = "placeholder"
        self.update()

    def _teardown_dynamic(self) -> None:
        if self._movie is not None:
            self._movie.stop()
            self._movie = None
        if self._sheet_timer is not None:
            self._sheet_timer.stop()
            self._sheet_timer = None
        self._sheet_elapsed = None
        self._pixmap = None
        self._sheet = None

    # —— 各类型加载 ——

    def _load_image(self, path: str) -> None:
        pm = QPixmap(path)
        if pm.isNull():
            self._kind = "placeholder"
            return
        self._pixmap = pm
        self._kind = "image"

    def _load_gif(self, path: str) -> None:
        movie = QMovie(path)
        if not movie.isValid():
            self._kind = "placeholder"
            return
        self._movie = movie
        movie.frameChanged.connect(lambda _i: self.update())
        movie.start()
        self._kind = "gif"

    def _load_spritesheet(self, path: str, grid: Optional[dict]) -> None:
        sheet = QPixmap(path)
        if sheet.isNull():
            self._kind = "placeholder"
            return
        self._sheet = sheet
        self._sheet_cols, self._sheet_rows = _normalize_sheet_grid(grid)
        self._sheet_elapsed = QElapsedTimer()
        self._sheet_elapsed.start()
        self._sheet_timer = QTimer(self)
        self._sheet_timer.setInterval(120)  # 第一行循环，约 8fps，够当形象动效
        self._sheet_timer.timeout.connect(self.update)
        self._sheet_timer.start()
        self._kind = "spritesheet"

    # —— 绘制 ——

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        rect = QRect(0, 0, self._size, self._size)

        if self._kind == "image" and self._pixmap is not None:
            self._draw_pixmap_clipped(p, self._pixmap, rect)
        elif self._kind == "gif" and self._movie is not None:
            self._draw_pixmap_clipped(p, self._movie.currentPixmap(), rect)
        elif self._kind == "spritesheet" and self._sheet is not None:
            self._draw_sheet_frame(p, rect)
        else:
            self._draw_placeholder(p, rect)

    def _draw_pixmap_clipped(self, p: QPainter, pm: QPixmap, rect: QRect) -> None:
        if pm.isNull():
            self._draw_placeholder(p, rect)
            return
        path = QPainterPath()
        path.addRoundedRect(float(rect.x()), float(rect.y()), float(rect.width()), float(rect.height()), 12, 12)
        p.setClipPath(path)
        scaled = pm.scaled(
            rect.size(),
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        # 居中裁切
        x = rect.x() + (rect.width() - scaled.width()) // 2
        y = rect.y() + (rect.height() - scaled.height()) // 2
        p.drawPixmap(x, y, scaled)
        p.setClipping(False)

    def _draw_sheet_frame(self, p: QPainter, rect: QRect) -> None:
        if self._sheet is None or self._sheet_elapsed is None:
            self._draw_placeholder(p, rect)
            return
        cell_w = self._sheet.width() // max(1, self._sheet_cols)
        cell_h = self._sheet.height() // max(1, self._sheet_rows)
        if cell_w <= 0 or cell_h <= 0:
            self._draw_placeholder(p, rect)
            return
        # 只播第一行（idle 行）循环，约 8fps。
        frame = int(self._sheet_elapsed.elapsed() / 120) % self._sheet_cols
        src = QRect(frame * cell_w, 0, cell_w, cell_h)
        path = QPainterPath()
        path.addRoundedRect(float(rect.x()), float(rect.y()), float(rect.width()), float(rect.height()), 12, 12)
        p.setClipPath(path)
        p.drawPixmap(rect, self._sheet, src)
        p.setClipping(False)

    def _draw_placeholder(self, p: QPainter, rect: QRect) -> None:
        # 染色圆底 + 首字
        bg = QColor(self._tint)
        bg.setAlpha(60)
        p.setBrush(bg)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(rect.adjusted(2, 2, -2, -2))
        p.setPen(QColor(self._tint))
        font = QFont()
        font.setPointSize(max(10, self._size // 3))
        font.setBold(True)
        p.setFont(font)
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._glyph)

    @property
    def kind(self) -> str:
        return self._kind
