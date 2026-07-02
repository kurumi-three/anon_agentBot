"""Live2D 离屏渲染器（进程级单例）。

为什么离屏：主桌宠窗是 Frameless + Tool + WA_TranslucentBackground，在这种半透明
无边框窗里直接嵌 QOpenGLWidget 子控件，Windows 上常出现黑底 / 丢 alpha 的合成问题。
故改为：用一个离屏 GL 上下文把 Live2D 模型渲到带 alpha 的 FBO，再读成 QImage，交给
普通 QWidget 的 paintEvent 走 QPainter 合成——与现有 PetSprite 的绘制路径一致，半透明
窗里不黑。

设计：单例 + 单离屏上下文，所有模型共用，glInit 只一次。任何一步失败（无 GPU、库缺失、
模型坏）都吞掉异常并把 self._ok 置否，相关接口返回 None，上层据此回退到 Doro 立绘，绝不崩。

底座不带任何 Live2D 素材；模型 100% 由用户在配置里指定本地路径。
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QSize
from PySide6.QtGui import QImage, QOffscreenSurface, QOpenGLContext, QSurfaceFormat

from .log import get_logger

_log = get_logger("live2d_render")


class Live2DModelHandle:
    """一个已加载模型的句柄。对上层不透明，只用于 render/drag/motion 的入参。"""

    def __init__(self, model, model_path: str) -> None:
        self.model = model            # live2d.v3.LAppModel
        self.model_path = model_path
        self.canvas_w = 0.0
        self.canvas_h = 0.0


class Live2DRenderer:
    """离屏渲染 Live2D 模型为 QImage 的单例。线程亲和：只在 GUI 线程用。"""

    _instance: Optional["Live2DRenderer"] = None

    @classmethod
    def instance(cls) -> "Live2DRenderer":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self) -> None:
        self._ctx: Optional[QOpenGLContext] = None
        self._surface: Optional[QOffscreenSurface] = None
        self._fbo = None                       # QOpenGLFramebufferObject，按尺寸复用
        self._fbo_size: Optional[QSize] = None
        self._l2d = None                       # live2d.v3 模块
        self._handles: list[Live2DModelHandle] = []
        self._global_inited = False            # live2d.init() 是否已调
        self._gl_inited = False                # live2d.glInit() 是否已调（本上下文）
        self._ok: Optional[bool] = None        # None=未初始化, True/False=初始化结果
        self._disposed = False

    # —— 懒初始化离屏上下文 ——

    def _ensure_ready(self) -> bool:
        """首次调用时建离屏上下文并初始化 Live2D。返回是否可用。失败只标记不抛。"""
        if self._ok is not None:
            return self._ok
        try:
            import live2d.v3 as live2d  # 延迟导入：未装库时不影响其余功能
            self._l2d = live2d

            fmt = QSurfaceFormat()
            fmt.setAlphaBufferSize(8)
            fmt.setDepthBufferSize(24)
            fmt.setStencilBufferSize(8)

            surface = QOffscreenSurface()
            surface.setFormat(fmt)
            surface.create()
            if not surface.isValid():
                raise RuntimeError("QOffscreenSurface 创建失败（可能无 GPU/驱动）")

            ctx = QOpenGLContext()
            ctx.setFormat(fmt)
            if not ctx.create():
                raise RuntimeError("QOpenGLContext 创建失败")
            if not ctx.makeCurrent(surface):
                raise RuntimeError("makeCurrent 失败")

            self._surface = surface
            self._ctx = ctx

            if not self._global_inited:
                live2d.init()
                self._global_inited = True
            live2d.glInit()
            self._gl_inited = True

            ctx.doneCurrent()
            self._ok = True
        except Exception as e:  # noqa: BLE001
            _log.warning(f"离屏渲染器不可用，回退立绘：{e}")
            self._ok = False
            self._teardown_ctx()
        return self._ok

    def _make_current(self) -> bool:
        if self._ctx is None or self._surface is None:
            return False
        return self._ctx.makeCurrent(self._surface)

    # —— 模型加载 ——

    def load_model(self, model_path: str) -> Optional[Live2DModelHandle]:
        """加载 .model3.json，返回句柄；不可用或失败返回 None。"""
        if self._disposed or not self._ensure_ready():
            return None
        if not self._make_current():
            return None
        try:
            model = self._l2d.LAppModel()
            model.LoadModelJson(model_path)  # 在当前上下文内自动 CreateRenderer
            model.SetAutoBlinkEnable(True)
            model.SetAutoBreathEnable(True)
            handle = Live2DModelHandle(model, model_path)
            try:
                cw, ch = model.GetCanvasSize()
                handle.canvas_w, handle.canvas_h = float(cw), float(ch)
            except Exception:  # noqa: BLE001
                handle.canvas_w = handle.canvas_h = 0.0
            self._handles.append(handle)
            return handle
        except Exception as e:  # noqa: BLE001
            _log.warning(f"模型加载失败 {model_path}：{e}")
            return None
        finally:
            self._ctx.doneCurrent()

    # —— 每帧渲染 ——

    def render(self, handle: Live2DModelHandle, width: int, height: int) -> Optional[QImage]:
        """把模型渲成 width×height（物理像素）的带 alpha QImage；失败返回 None。"""
        if self._disposed or handle is None or self._ok is not True:
            return None
        width = max(1, int(width))
        height = max(1, int(height))
        if not self._make_current():
            return None
        try:
            from PySide6.QtOpenGL import QOpenGLFramebufferObject, QOpenGLFramebufferObjectFormat

            size = QSize(width, height)
            if self._fbo is None or self._fbo_size != size:
                fmt = QOpenGLFramebufferObjectFormat()
                fmt.setInternalTextureFormat(0x8058)  # GL_RGBA8
                self._fbo = QOpenGLFramebufferObject(size, fmt)
                self._fbo_size = size
            self._fbo.bind()
            try:
                from OpenGL import GL
                GL.glViewport(0, 0, width, height)
            except Exception:  # noqa: BLE001
                pass
            self._l2d.clearBuffer(0.0, 0.0, 0.0, 0.0)
            handle.model.Resize(width, height)
            handle.model.Update()
            handle.model.Draw()
            self._fbo.release()
            return self._fbo.toImage()  # premultiplied alpha QImage
        except Exception as e:  # noqa: BLE001
            _log.warning(f"渲染失败：{e}")
            return None
        finally:
            self._ctx.doneCurrent()

    # —— 交互转发 ——

    def drag(self, handle: Live2DModelHandle, x: float, y: float) -> None:
        if handle is None or self._ok is not True:
            return
        try:
            handle.model.Drag(x, y)
        except Exception:  # noqa: BLE001
            pass

    def start_random_motion(self, handle: Live2DModelHandle, group: Optional[str] = None) -> None:
        if handle is None or self._ok is not True:
            return
        try:
            handle.model.StartRandomMotion(group)
        except Exception:  # noqa: BLE001
            pass

    def set_expression(self, handle: Live2DModelHandle, expression_id: str) -> None:
        if handle is None or self._ok is not True:
            return
        try:
            handle.model.SetExpression(expression_id)
        except Exception:  # noqa: BLE001
            pass

    # —— 退出清理 ——

    def dispose(self) -> None:
        """退出时调（接 app.aboutToQuit）。释放 renderer + GL + Live2D 框架。"""
        if self._disposed:
            return
        self._disposed = True
        try:
            if self._ok and self._make_current():
                for h in self._handles:
                    try:
                        h.model.DestroyRenderer()
                    except Exception:  # noqa: BLE001
                        pass
                if self._fbo is not None:
                    try:
                        self._fbo.release()
                    except Exception:  # noqa: BLE001
                        pass
                if self._l2d is not None and self._gl_inited:
                    try:
                        self._l2d.glRelease()
                    except Exception:  # noqa: BLE001
                        pass
                self._ctx.doneCurrent()
            if self._l2d is not None and self._global_inited:
                try:
                    self._l2d.dispose()
                except Exception:  # noqa: BLE001
                    pass
        finally:
            self._handles.clear()
            self._fbo = None
            self._teardown_ctx()

    def _teardown_ctx(self) -> None:
        self._ctx = None
        self._surface = None
