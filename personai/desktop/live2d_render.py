"""Live2D 离屏渲染器（进程级单例）。

为什么离屏：主桌宠窗是 Frameless + Tool + WA_TranslucentBackground，在这种半透明
无边框窗里直接嵌 QOpenGLWidget 子控件，Windows 上常出现黑底 / 丢 alpha 的合成问题。
故改为：用一个离屏 GL 上下文把 Live2D 模型渲到带 alpha 的 FBO，再读成 QImage，交给
普通 QWidget 的 paintEvent 走 QPainter 合成——与占位控件共用绘制路径，半透明
窗里不黑。

设计：单例 + 单离屏上下文，所有模型共用，glInit 只一次。任何一步失败（无 GPU、库缺失、
模型坏）都吞掉异常并把 self._ok 置否，相关接口返回 None，上层据此回退到 占位外观，绝不崩。

底座不带任何 Live2D 素材；模型 100% 由用户在配置里指定本地路径。
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
import time
from typing import Optional

from PySide6.QtCore import QSize
from PySide6.QtGui import QImage, QOffscreenSurface, QOpenGLContext, QSurfaceFormat

from personai.common.log import get_logger

_log = get_logger("live2d_render")


def _load_expression_parameter_ops(
    model_path: str, expression_names: list[str]
) -> tuple[list[tuple[str, float, str]], list[str]]:
    """把启动表情解析成每帧参数操作；无法解析的名字交回 Live2D 表情系统。

    水印/服装开关常被做成 Expression，但一次 SetExpression 会在后续 Update()
    中被动作重置。启动表情应当是持久状态，因此把 exp3 参数在每帧 Draw 前重放。
    """
    try:
        model_file = Path(model_path)
        model_data = json.loads(model_file.read_text(encoding="utf-8"))
        expressions = model_data.get("FileReferences", {}).get("Expressions", [])
        files = {
            item.get("Name"): item.get("File")
            for item in expressions
            if isinstance(item, dict)
        }
    except Exception:  # noqa: BLE001
        return [], list(expression_names)

    ops: list[tuple[str, float, str]] = []
    fallback: list[str] = []
    for name in expression_names:
        relative = files.get(name)
        if not relative:
            fallback.append(name)
            continue
        try:
            data = json.loads((model_file.parent / relative).read_text(encoding="utf-8"))
            parsed: list[tuple[str, float, str]] = []
            for item in data.get("Parameters", []):
                pid = item.get("Id")
                value = item.get("Value")
                if not isinstance(pid, str) or not isinstance(value, (int, float)):
                    continue
                parsed.append((pid, float(value), str(item.get("Blend", "Add"))))
            if parsed:
                ops.extend(parsed)
            else:
                fallback.append(name)
        except Exception:  # noqa: BLE001
            fallback.append(name)
    return ops, fallback


class Live2DModelHandle:
    """一个已加载模型的句柄。对上层不透明，只用于 render/drag/motion 的入参。"""

    def __init__(self, model, model_path: str) -> None:
        self.model = model            # live2d.v3.LAppModel
        self.model_path = model_path
        self.canvas_w = 0.0
        self.canvas_h = 0.0
        # Resize is model-level state. Repeating it every frame can reset
        # native motion state for some models, especially after crop changes.
        self._last_resize: Optional[tuple[int, int]] = None
        self.emotion_expr: Optional[str] = None  # 当前叠加的情绪表情 ID
        self.emotion_params: dict[str, float] = {}  # 开关参数式情绪(无 exp3 的模型)
        self.mouth_open: Optional[float] = None  # 语音口型 0~1;None = 不接管嘴
        self.persistent_param_ops: list[tuple[str, float, str]] = []
        self.param_offsets: dict[str, float] = {}  # 手势参数偏移,每帧叠加(加法,盖在动画上)
        self.gaze: Optional[tuple[float, float]] = None  # 视线 (nx,ny) ∈[-1,1];None=不接管
        # 标准通道 → 本模型实际写入的参数(物理驱动的头部角度改写它的物理输入)
        self.channels: dict[str, str] = {}
        self._last_update = 0.0
        # 最近一次由上层请求的动作组。某些 Cubism 运行库在 Resize 后会
        # 清空 motion manager；尺寸切换完成后需要把动作重新挂回去。
        self.motion_group: Optional[str] = None
        self.motion_started = False
        self.motion_started_update = -1
        self.motion_restart_count = 0
        self.update_count = 0
        self.render_size: Optional[tuple[int, int]] = None
        # 缓存参数名→索引(不存在记 None)与量程,首次写入时填
        self._param_idx: dict[str, Optional[int]] = {}
        self._param_range: dict[int, tuple[float, float]] = {}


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
        self._make_current_fails = 0           # makeCurrent 连续失败次数(节流日志用)
        # 每帧回读缓冲:FBO.toImage() 每帧都要新分配一张 w*h*4 的 QImage 再做一次
        # 完整 glReadPixels;30fps 下每秒几十兆的分配/释放全落在 GUI 线程上
        # (表现为聊天流式出字时桌宠动作一顿一顿)。改成像素读进常驻 numpy 缓冲,
        # QImage 只做零拷贝包装,尺寸不变时全程零分配。
        self._readback_scratch = None          # numpy (render_h, w, 4) uint8,原样读回
        self._readback_key: Optional[tuple[int, int]] = None
        self._readback_out = None              # numpy (visible_h, w, 4) uint8,裁剪+翻转后
        self._readback_image: Optional[QImage] = None
        self._readback_out_key: Optional[tuple[int, int]] = None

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
        """切到离屏上下文。失败会让 render() 返回 None,画面定格在上一帧——
        原先这里一声不吭,用户报「桌宠卡住」时日志一片干净,根本无从下手。
        按次数节流记账,既留证据又不刷屏。
        """
        if self._ctx is None or self._surface is None:
            self._note_current_failure("上下文或离屏表面已不存在")
            return False
        if self._ctx.makeCurrent(self._surface):
            if self._make_current_fails:
                _log.info(
                    "GL 上下文已恢复(失败了 %d 次)", self._make_current_fails
                )
                self._make_current_fails = 0
            return True
        self._note_current_failure("makeCurrent 返回 False(上下文可能已丢失)")
        return False

    def _note_current_failure(self, why: str) -> None:
        self._make_current_fails += 1
        if self._make_current_fails in (1, 30, 300, 3000):
            _log.warning(
                "GL makeCurrent 失败第 %d 次:%s —— 立绘将定格不动",
                self._make_current_fails,
                why,
            )

    # —— 模型加载 ——

    def load_model(self, model_path: str, init_expressions: list[str] | None = None,
                   channels: dict[str, str] | None = None) -> Optional[Live2DModelHandle]:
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
            handle.channels = dict(channels or {})
            if init_expressions:
                ops, fallback = _load_expression_parameter_ops(model_path, init_expressions)
                handle.persistent_param_ops = ops
                for expr in fallback:
                    try:
                        model.SetExpression(expr)
                    except Exception:  # noqa: BLE001
                        pass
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

    def render(
        self,
        handle: Live2DModelHandle,
        width: int,
        height: int,
        visible_height: Optional[int] = None,
    ) -> Optional[QImage]:
        """把模型渲成 width×height（物理像素）的带 alpha QImage；失败返回 None。

        visible_height: 只回读顶部这么多行（屏幕上方=模型头部）。呼叫方按
        「渲染完整高度、只显示上面一截」做底部裁剪时传它,裁切就并进了回读的
        那次拷贝里,不再多一次 copy + SmoothTransformation 缩放。
        返回的 QImage 是常驻缓冲的零拷贝包装:内容每帧更新,但对象/内存不变。
        """
        if self._disposed or handle is None or self._ok is not True:
            return None
        width = max(1, int(width))
        height = max(1, int(height))
        if not self._make_current():
            return None
        try:
            from PySide6.QtOpenGL import QOpenGLFramebufferObject, QOpenGLFramebufferObjectFormat

            # 渲染尺寸跟随请求值。原先只在第一次赋值、之后永不更新,于是切到
            # 聊天态(立绘 260x152)后仍按全身态的 240x468 渲染,再由调用方
            # 每帧做一次 SmoothTransformation 缩放 —— 白烧一份 CPU。
            # 只有 2 个尺寸来回切,FBO 重建一次不算贵,远比每帧缩放便宜。
            if handle.render_size != (width, height):
                handle.render_size = (width, height)
            render_w, render_h = handle.render_size
            size = QSize(render_w, render_h)
            if self._fbo is None or self._fbo_size != size:
                fmt = QOpenGLFramebufferObjectFormat()
                fmt.setInternalTextureFormat(0x8058)  # GL_RGBA8
                self._fbo = QOpenGLFramebufferObject(size, fmt)
                self._fbo_size = size
            self._fbo.bind()
            try:
                from OpenGL import GL
                GL.glViewport(0, 0, render_w, render_h)
            except Exception:  # noqa: BLE001
                pass
            self._l2d.clearBuffer(0.0, 0.0, 0.0, 0.0)
            resize_key = (render_w, render_h)
            if handle._last_resize != resize_key:
                handle.model.Resize(render_w, render_h)
                handle._last_resize = resize_key
                if handle.motion_group:
                    try:
                        handle.model.StartRandomMotion(handle.motion_group)
                        handle.motion_started = True
                        handle.motion_started_update = handle.update_count
                    except Exception:  # noqa: BLE001
                        pass
            # A submitted motion is not necessarily still playing. Some
            # wrappers ignore motion3 Loop and stop this model after ~3.48 s.
            if handle.motion_started and handle.update_count > handle.motion_started_update:
                try:
                    if handle.model.IsMotionFinished():
                        handle.motion_started = False
                        handle.motion_restart_count += 1
                        if handle.motion_restart_count in (1, 10, 100):
                            _log.debug(
                                "Live2D 动作组 %s 已结束，自动续播（第 %d 次）",
                                handle.motion_group,
                                handle.motion_restart_count,
                            )
                except Exception:  # noqa: BLE001
                    pass
            if not handle.motion_started:
                group = handle.motion_group
                if not group:
                    try:
                        groups = list(handle.model.GetMotionGroups() or [])
                    except Exception:
                        groups = []
                    group = "Idle" if "Idle" in groups else (groups[0] if groups else None)
                if group:
                    try:
                        handle.model.StartRandomMotion(group)
                        handle.motion_group = group
                        handle.motion_started = True
                        handle.motion_started_update = handle.update_count
                    except Exception:
                        pass
            self._update_model(handle)
            handle.update_count += 1
            handle.model.Draw()
            # 在 FBO 还绑着时就读回来,省掉一次 bind/release 往返
            image = self._readback(width, height, visible_height)
            self._fbo.release()
            out_h = height if visible_height is None else max(1, min(height, int(visible_height)))
            if image is None:
                image = self._fbo.toImage()  # premultiplied alpha QImage
            if image.width() != width or image.height() != out_h:
                from PySide6.QtCore import Qt
                image = image.scaled(width, out_h, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            return image
        except Exception as e:  # noqa: BLE001
            _log.warning(f"渲染失败：{e}")
            return None
        finally:
            # Always release the FBO when a native call raises. Leaving it
            # bound can make every following crop frame stale.
            try:
                if self._fbo is not None and self._fbo.isBound():
                    self._fbo.release()
            except Exception:
                pass
            self._ctx.doneCurrent()

    def _readback(
        self, width: int, height: int, visible_height: Optional[int] = None
    ) -> Optional[QImage]:
        """把当前绑定的 FBO 读进常驻缓冲，返回零拷贝 QImage；不可用返回 None。

        - 常驻 numpy 缓冲 + QImage 零拷贝包装：尺寸不变时不再分配内存。
        - 裁切并进拷贝：GL 原点在左下，屏幕上方的可见区域正好是缓冲末尾几行，
          倒序拷一次就同时完成了裁剪和上下翻转，省掉上层一次 copy + 缩放。
        任何一步失败都返回 None，呼叫方回退到 FBO.toImage()。
        """
        try:
            import numpy as np
            from OpenGL import GL
        except Exception as e:  # noqa: BLE001 — 缺 numpy/PyOpenGL 时退回旧路径
            _log.debug("回读缓冲不可用，退回 FBO.toImage()：%s", e)
            return None
        width = max(1, int(width))
        height = max(1, int(height))
        out_h = height if visible_height is None else max(1, min(height, int(visible_height)))
        key = (width, height)
        try:
            if self._readback_key != key or self._readback_scratch is None:
                self._readback_scratch = np.empty((height, width, 4), dtype=np.uint8)
                self._readback_key = key
            GL.glReadPixels(
                0, 0, width, height, GL.GL_RGBA, GL.GL_UNSIGNED_BYTE,
                self._readback_scratch,
            )
            out_key = (width, out_h)
            if self._readback_out_key != out_key or self._readback_out is None:
                self._readback_out = np.empty((out_h, width, 4), dtype=np.uint8)
                # QImage 只包一层指针，不复制；缓冲由 self 持有，随帧更新
                self._readback_image = QImage(
                    memoryview(self._readback_out),
                    width,
                    out_h,
                    int(self._readback_out.strides[0]),
                    QImage.Format.Format_RGBA8888_Premultiplied,
                )
                if self._readback_image.isNull():
                    self._readback_image = None
                    self._readback_out = None
                    self._readback_out_key = None
                    return None
                self._readback_out_key = out_key
            # 末尾 out_h 行整体倒序 = 屏幕上方的可见区域（正序、自上而下）
            self._readback_out[:] = self._readback_scratch[height - out_h:][::-1]
            return self._readback_image
        except Exception as e:  # noqa: BLE001 — 驱动/USM 不支持时退回 toImage
            if not getattr(self, "_readback_failed_once", False):
                self._readback_failed_once = True
                _log.warning(f"glReadPixels 回读失败，退回 FBO.toImage()：{e}")
            self._readback_scratch = None
            self._readback_key = None
            return None

    # 视线满偏时头/眼各转多少(Cubism 标准量程):头 ±30°、身 ±10°、眼 ±1
    _GAZE_MAP = (
        ("ParamAngleX", 30.0, 0),   # (参数, 满偏值, 用 nx=0 还是 ny=1)
        ("ParamAngleY", 30.0, 1),
        ("ParamEyeBallX", 1.0, 0),
        ("ParamEyeBallY", 1.0, 1),
        ("ParamBodyAngleX", 10.0, 0),
    )

    def _param_index(self, handle: Live2DModelHandle, pid: str) -> Optional[int]:
        """参数名→索引,缓存在句柄上(索引是 per-model 的);不存在返回 None 并记住。"""
        if pid in handle._param_idx:
            return handle._param_idx[pid]
        try:
            ids = list(handle.model.GetParamIds())
            idx = ids.index(pid) if pid in ids else None
        except Exception:  # noqa: BLE001
            return None
        handle._param_idx[pid] = idx
        return idx

    def _update_model(self, handle: Live2DModelHandle) -> None:
        """Cubism 的 Update(dt) 拆开执行,在表情之后、物理之前写入覆盖值。

        原生 Update 依次是:还原保存的参数→动作→保存→眨眼→表情→拖拽→呼吸→
        物理→姿势。保存点在动作之后,所以这里不保存的写入只影响本帧;以前在
        Update 之后用「设置并保存」叠加偏移,偏移会变成下一帧的基线逐帧累积,
        头一路歪到量程尽头。写在物理之前,头发/衣服等次级物理也跟着头动;
        头部角度由物理驱动的模型则改写它的物理输入,不和模拟抢参数。
        步骤与原生 Update 相同,本机三个模型逐帧比对画面一致。
        """
        raw = getattr(handle.model, "_model", None)
        if raw is None:  # 测试替身或旧封装:退回原生整体更新,只是不接管参数
            handle.model.Update()
            return
        now = time.monotonic()
        dt = min(max(now - handle._last_update, 0.0), 0.1) if handle._last_update else 1 / 30
        handle._last_update = now
        raw.LoadParameters()
        updated = raw.UpdateMotion(dt) if not raw.IsMotionFinished() else False
        raw.SaveParameters()
        if not updated:
            raw.UpdateBlink(dt)
        raw.UpdateExpression(dt)
        raw.UpdateDrag(dt)
        raw.UpdateBreath(dt)
        self._apply_overrides(handle, raw)
        raw.UpdatePhysics(dt)
        raw.UpdatePose(dt)

    def _write(self, raw, handle: Live2DModelHandle, pid: Optional[str], value: float, *, add: bool = False) -> None:
        idx = self._param_index(handle, pid) if pid else None
        if idx is None:
            return
        try:
            if idx not in handle._param_range:
                handle._param_range[idx] = (raw.GetParameterMinimumValue(idx), raw.GetParameterMaximumValue(idx))
            low, high = handle._param_range[idx]
            target = raw.GetParameterValue(idx) + value if add else value
            raw.SetParameterValue(idx, min(max(target, low), high), 1.0)
        except Exception:  # noqa: BLE001 — 单个参数失败不影响本帧其余写入
            pass

    @staticmethod
    def _target(handle: Live2DModelHandle, standard: str) -> Optional[str]:
        """标准通道在本模型里实际写哪个参数;档案判定不可写时返回 None。"""
        return handle.channels.get(standard) if handle.channels else standard

    def _apply_overrides(self, handle: Live2DModelHandle, raw) -> None:
        """表情之后、物理之前:写入视线、手势、口型和开关情绪,只作用于本帧。"""
        # 启动表情是持久状态（水印/服装开关等），每帧重放以免被动作重置。
        for pid, value, blend in handle.persistent_param_ops:
            mode = blend.lower()
            if mode == "multiply":
                idx = self._param_index(handle, pid)
                if idx is not None:
                    self._write(raw, handle, pid, raw.GetParameterValue(idx) * value)
            else:
                self._write(raw, handle, pid, value, add=mode == "add")
        for pid, value in handle.emotion_params.items():
            self._write(raw, handle, pid, value)
        # 视线跟随:直接按 nx/ny 写头/眼角度,不经 Drag 阻尼
        if handle.gaze is not None:
            for standard, span, axis in self._GAZE_MAP:
                self._write(raw, handle, self._target(handle, standard), handle.gaze[axis] * span)
        # 手势偏移:叠在动作/视线之上
        for standard, offset in handle.param_offsets.items():
            self._write(raw, handle, self._target(handle, standard), offset, add=True)
        # 语音口型:盖过动作/表情里的嘴
        if handle.mouth_open is not None:
            self._write(raw, handle, self._target(handle, "ParamMouthOpenY"), float(handle.mouth_open))

    # —— 交互转发 ——

    @contextmanager
    def _current(self):
        """在自己的 GL 上下文里执行原生 Live2D 调用。

        Cubism 的原生调用必须在创建它的 GL 上下文内进行。在上下文之外调用是
        未定义行为:轻则状态错乱,重则显卡驱动卡住——而卡住的是 GUI 线程,
        桌宠又是置顶窗口,结果就是整个窗口挂死、连它盖住的那片屏幕都点不动。

        进不去上下文时 yield False,调用方直接跳过,绝不裸调。
        """
        if self._disposed or self._ok is not True or not self._make_current():
            yield False
            return
        try:
            yield True
        finally:
            self._ctx.doneCurrent()

    def hit_part(self, handle: Live2DModelHandle, x: float, y: float) -> list:
        """命中测试。坐标用最近一次 Resize 的坐标系(渲染物理像素)。

        必须由渲染器代理:立绘控件直接碰 handle.model 就会漏掉上下文。
        """
        if handle is None:
            return []
        with self._current() as ready:
            if not ready:
                return []
            try:
                return list(handle.model.HitPart(float(x), float(y), False) or [])
            except Exception:  # noqa: BLE001
                return []

    def drag(self, handle: Live2DModelHandle, x: float, y: float) -> None:
        """记录视线目标(实际在渲染时直接写参数)。对目标做 lerp 缓动,
        让视线平滑滑向鼠标而非瞬间锁定(替代 Drag 阻尼,但不依赖 dt)。

        纯 Python 计算,不碰原生模型,所以不需要 GL 上下文。
        """
        if handle is None or self._ok is not True:
            return
        tx = max(-1.0, min(1.0, x))
        ty = max(-1.0, min(1.0, y))
        if handle.gaze is None:
            handle.gaze = (tx, ty)
        else:
            cx, cy = handle.gaze
            k = 0.25  # 每帧向目标靠拢 25%,~30fps 下约 0.2 秒到位,自然不拖沓
            handle.gaze = (cx + (tx - cx) * k, cy + (ty - cy) * k)

    def start_random_motion(self, handle: Live2DModelHandle, group: Optional[str] = None) -> None:
        if handle is None:
            return
        with self._current() as ready:
            if not ready:
                return
            try:
                handle.model.StartRandomMotion(group)
                handle.motion_group = group
                handle.motion_started = True
                handle.motion_started_update = handle.update_count
            except Exception:  # noqa: BLE001
                pass

    def set_expression(self, handle: Live2DModelHandle, expression_id: str) -> None:
        if handle is None:
            return
        with self._current() as ready:
            if not ready:
                return
            try:
                handle.model.SetExpression(expression_id)
            except Exception:  # noqa: BLE001
                pass

    def set_persistent_expressions(
        self, handle: Live2DModelHandle, expression_names: list[str]
    ) -> None:
        """动态更新常驻表情（装扮/配件/道具/水印开关），下一帧立即生效，不重置动作。"""
        if handle is None:
            return
        ops, fallback = _load_expression_parameter_ops(
            handle.model_path, list(expression_names)
        )
        handle.persistent_param_ops = ops
        if fallback:
            with self._current() as ready:
                if not ready:
                    return
                for expr in fallback:
                    try:
                        handle.model.SetExpression(expr)
                    except Exception:  # noqa: BLE001
                        pass

    def verify_watermark_expressions(
        self, handle: Live2DModelHandle, persistent_expressions: list[str]
    ) -> list[str]:
        """用一次极低分辨率离屏试渲比较像素 alpha，自动过滤反向极性的水印开关。

        若开启某水印表情后不透明像素减少（如『悠小喵』『14酱』），说明它是隐藏水印，保留开启；
        若开启后不透明像素反而增多，说明该模型作者把 1 做成了『打开水印』，自动剔除。
        """
        if handle is None or not persistent_expressions or self._ok is not True:
            return list(persistent_expressions)
        wm_candidates = [
            name for name in persistent_expressions
            if "水印" in name or "watermark" in name.lower()
        ]
        if not wm_candidates:
            return list(persistent_expressions)
        base_only = [name for name in persistent_expressions if name not in wm_candidates]
        try:
            self.set_persistent_expressions(handle, base_only)
            img_base = self.render(handle, 96, 192)
            if img_base is None or img_base.isNull():
                self.set_persistent_expressions(handle, persistent_expressions)
                return list(persistent_expressions)
            alpha_base = self._sample_alpha_sum(img_base)
            kept = list(base_only)
            for wm_name in wm_candidates:
                self.set_persistent_expressions(handle, kept + [wm_name])
                img_wm = self.render(handle, 96, 192)
                if img_wm is None or img_wm.isNull():
                    kept.append(wm_name)
                    continue
                alpha_wm = self._sample_alpha_sum(img_wm)
                if alpha_wm <= alpha_base:
                    kept.append(wm_name)
                else:
                    _log.info("自动跳过反向极性水印开关：%s (alpha %d > %d)", wm_name, alpha_wm, alpha_base)
            self.set_persistent_expressions(handle, kept)
            handle._last_resize = None
            return kept
        except Exception:  # noqa: BLE001
            self.set_persistent_expressions(handle, persistent_expressions)
            return list(persistent_expressions)

    @staticmethod
    def _sample_alpha_sum(image: QImage) -> int:
        w, h = image.width(), image.height()
        total = 0
        for y in range(0, h, 3):
            for x in range(0, w, 3):
                total += image.pixelColor(x, y).alpha()
        return total

    def set_emotion_params(self, handle: Live2DModelHandle, params: Optional[dict[str, float]]) -> None:
        """开关参数式情绪(如「7. 脸红」= 0/1 开关);None 或空 = 清掉。每帧在物理前写入。"""
        if handle is not None:
            handle.emotion_params = dict(params or {})

    def set_emotion_expression(
        self, handle: Live2DModelHandle, expression_id: Optional[str]
    ) -> None:
        """切换叠加的情绪表情;None = 清掉回默认脸。

        用 Add/RemoveExpression 叠加,不动加载时 SetExpression 设的常驻表情
        (如 14酱 的"关闭水印")。库不支持叠加 API 时静默降级为 no-op。
        """
        if handle is None:
            return
        if handle.emotion_expr == expression_id:
            return
        with self._current() as ready:
            if not ready:
                return
            try:
                if handle.emotion_expr:
                    handle.model.RemoveExpression(handle.emotion_expr)
            except Exception:  # noqa: BLE001
                pass
            handle.emotion_expr = None
            if expression_id:
                try:
                    handle.model.AddExpression(expression_id)
                    handle.emotion_expr = expression_id
                except Exception:  # noqa: BLE001
                    pass

    # —— 退出清理 ——

    def release_handle(self, handle: Optional[Live2DModelHandle]) -> None:
        """切换立绘时释放单个已加载模型的 GL 资源，避免热切换累积显存。"""
        if handle is None or self._disposed:
            return
        if handle in self._handles:
            self._handles.remove(handle)
        with self._current() as ready:
            if not ready:
                return
            try:
                handle.model.DestroyRenderer()
            except Exception:  # noqa: BLE001
                pass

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
            self._readback_scratch = None
            self._readback_out = None
            self._readback_image = None
            self._readback_key = None
            self._readback_out_key = None
            self._teardown_ctx()

    def _teardown_ctx(self) -> None:
        self._ctx = None
        self._surface = None
