"""代码驱动的 Live2D 小动作(参数动画)。

很多面捕模型(14酱、悠小喵)没有 motion3 动作文件,只能靠逐帧写参数让它动。
本模块是纯计算:手势 = 一组 参数ID → 波形函数(归一化时间 t∈[0,1] → 偏移量),
Live2DPet 每帧采样,渲染器在 Update() 后用 AddParameterValue 叠加——
是加法偏移,不覆盖鼠标跟随/待机动画,天然可组合。

两类触发:
- 情绪手势:set_emotion 时按情绪播一个(点头/摇头/歪头/低头…)
- 待机微动作:空闲 8~16 秒随机来一个小幅度版本,人不看它也活着
"""
from __future__ import annotations

import math
import random
import time
from typing import Callable, Optional

# 波形基元:输入归一化时间 t∈[0,1],输出该参数的偏移量
_Wave = Callable[[float], float]


def _osc(amp: float, cycles: float) -> _Wave:
    """往复摆动(点头/摇头):正弦振荡 × sin 包络(起止都归零)。"""
    return lambda t: amp * math.sin(2 * math.pi * cycles * t) * math.sin(math.pi * t)


def _lean(amp: float) -> _Wave:
    """单程倾斜再回正(歪头/低头):sin 包络,中段最大。"""
    return lambda t: amp * math.sin(math.pi * t)


def _jerk(amp: float) -> _Wave:
    """快速后仰再缓慢回正(惊讶):前 20% 冲到位,余下回落。"""
    return lambda t: amp * (t / 0.2) if t < 0.2 else amp * (1 - (t - 0.2) / 0.8)


# 手势库:名字 → (时长秒, {参数: 波形})
_GESTURES: dict[str, tuple[float, dict[str, _Wave]]] = {
    "nod": (1.1, {"ParamAngleY": _osc(-14, 2), "ParamBodyAngleY": _osc(-3, 2)}),
    "shake": (0.9, {"ParamAngleX": _osc(16, 3), "ParamBodyAngleX": _osc(4, 3)}),
    "tilt": (1.6, {"ParamAngleZ": _lean(16), "ParamBodyAngleZ": _lean(4)}),
    "shy": (2.2, {"ParamAngleY": _lean(-12), "ParamAngleZ": _lean(9), "ParamBodyAngleZ": _lean(3)}),
    "droop": (2.6, {"ParamAngleY": _lean(-16), "ParamBodyAngleY": _lean(-4)}),
    "surprise": (0.8, {"ParamAngleY": _jerk(10), "ParamBodyAngleY": _jerk(3)}),
    "sway": (2.4, {"ParamAngleZ": _osc(7, 1), "ParamBodyAngleZ": _osc(3, 1)}),
    "bounce": (1.0, {"ParamAngleY": _osc(8, 2), "ParamBodyAngleY": _osc(4, 2), "ParamAngleZ": _osc(5, 2)}),
}

# 情绪 → 手势
_EMOTION_GESTURE: dict[str, str] = {
    "开心": "bounce",
    "生气": "shake",
    "喜欢": "shy",
    "害羞": "shy",
    "难过": "droop",
    "惊讶": "surprise",
    "无奈": "sway",
    "得意": "nod",
    "疲惫": "droop",
    "调皮": "tilt",
    "平静": "sway",
}

# 待机微动作候选(幅度缩到 0.4,别太抢戏)
_IDLE_POOL = ["tilt", "sway", "nod"]
_IDLE_SCALE = 0.4
_IDLE_MIN_GAP = 8.0
_IDLE_MAX_GAP = 16.0


class GestureEngine:
    """采样式手势播放器。线程无关,只在 UI 线程用。"""

    def __init__(self) -> None:
        self._active: Optional[dict[str, _Wave]] = None
        self._start = 0.0
        self._duration = 0.0
        self._scale = 1.0
        self._next_idle = time.monotonic() + random.uniform(_IDLE_MIN_GAP, _IDLE_MAX_GAP)
        self.idle_enabled = True

    def play(self, name: str, scale: float = 1.0) -> None:
        gesture = _GESTURES.get(name)
        if gesture is None:
            return
        self._duration, self._active = gesture
        self._start = time.monotonic()
        self._scale = scale

    def play_emotion(self, emotion: str) -> None:
        name = _EMOTION_GESTURE.get(emotion)
        if name:
            self.play(name)

    def sample(self) -> dict[str, float]:
        """当前帧的参数偏移;无手势时顺带调度待机微动作。"""
        now = time.monotonic()
        if self._active is not None:
            t = (now - self._start) / self._duration
            if t >= 1.0:
                self._active = None
                self._next_idle = now + random.uniform(_IDLE_MIN_GAP, _IDLE_MAX_GAP)
            else:
                return {pid: wave(t) * self._scale for pid, wave in self._active.items()}
        if self.idle_enabled and now >= self._next_idle:
            self.play(random.choice(_IDLE_POOL), scale=_IDLE_SCALE)
        return {}
