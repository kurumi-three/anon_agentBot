"""Reserved local Laya model API, loaded only by an explicit caller.

The desktop startup, chat and Harness tool loop do not invoke this model.
Existing weights, model/device settings, decide() and explicit preload helpers
remain available for future integrations. Choice, score and noul questions keep
their existing contracts; an unavailable or disabled model returns None.
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from personai.config import get_personai_dir, load_app_config
from personai.common.log import get_logger

_log = get_logger("decision")

_REPO = "convaiinnovations/laya"
_SUBFOLDERS = {
    "english": None,
    "multilingual": "multilingual",
    "typed-decisions": "typed-decisions",
}
_DEFAULT_MODEL = "multilingual"

# state 太长会挤掉问题的 token 预算（多语言检查点上下文 1024，问题头占 256），
# 这里先截一刀；调用方应自己把 state 精简到「专家看一眼就能判」的程度。
_STATE_CLIP = 1500
_LOG_STATE_CLIP = 300


def load_decision_config() -> dict[str, Any]:
    cfg = load_app_config().get("decision")
    cfg = cfg if isinstance(cfg, dict) else {}
    model = str(cfg.get("model") or _DEFAULT_MODEL).strip().lower()
    if model not in _SUBFOLDERS:
        model = _DEFAULT_MODEL
    device = str(cfg.get("device") or "auto").strip().lower()
    enabled = bool(cfg.get("enabled", False))
    # 环境变量覆盖:PERSONAI_DECISION_ENABLED=0 强制关(测试 / 临时排障),=1 强制开。
    override = os.environ.get("PERSONAI_DECISION_ENABLED", "").strip().lower()
    if override in ("0", "false", "off", "no"):
        enabled = False
    elif override in ("1", "true", "on", "yes"):
        enabled = True
    return {
        "enabled": enabled,
        "model": model,
        "device": None if device in ("", "auto") else device,
        "log": bool(cfg.get("log", True)),
        "preload": bool(cfg.get("preload", False)),
    }


def is_enabled() -> bool:
    return load_decision_config()["enabled"]


def available() -> bool:
    """laya 及其依赖是否装了（不加载权重）。"""
    try:
        import laya  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


def _decisions_log_path() -> Path:
    return get_personai_dir() / "logs" / "decisions.jsonl"


def _clip_state(state: Any, limit: int) -> Any:
    if isinstance(state, str):
        return state if len(state) <= limit else state[: limit - 1] + "…"
    try:
        text = json.dumps(state, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(state)
    if len(text) <= limit:
        return state
    return text[: limit - 1] + "…"


class DecisionEngine:
    """进程单例决策引擎，懒加载，首次推理时才拉权重、加载模型。

    默认关闭（app-config `decision.enabled` = false）。关闭时 decide() 返回空字典，
    调用方按无分诊走。开着但模型加载失败（没装 torch/laya、权重下载失败、显存不够…）
    也返回空字典，同样降级。每次推理写一行 JSONL 到 logs/decisions.jsonl，
    是未来微调的数据集。

    检查点选择（app-config `decision.model`，默认 "multilingual"）：
      - "multilingual": 多语言基础模型，~100MB，中文直接分布内，速度快
      - "typed-decisions": 类型决策专用，~850MB，英文底座，中文分布外
      - "english": 英语专用，~850MB，仅当 state/instructions 全英文时考虑
    """
    """进程级单例，见模块说明。直接用模块函数 `decide()` 即可，很少需要碰它。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._agent: Any = None
        self._loaded_key: Optional[tuple[str, Optional[str]]] = None
        self._load_error: Optional[str] = None
        self._log_lock = threading.Lock()

    # ---- 加载 ----
    def _ensure_loaded(self, *, force: bool = False) -> bool:
        cfg = load_decision_config()
        key = (cfg["model"], cfg["device"])
        with self._lock:
            if self._agent is not None and self._loaded_key == key:
                return True
            if self._load_error and not force and self._loaded_key == key:
                return False
            try:
                import laya
            except Exception as exc:  # noqa: BLE001
                self._load_error = f"laya 未安装: {exc}"
                self._loaded_key = key
                _log.info("决策层不可用（%s），走规则/主模型", self._load_error)
                return False
            started = time.perf_counter()
            try:
                # PyTorch's default uses all logical cores. A small foreground
                # helper must leave CPU time for Qt, audio and the compositor.
                import torch
                if torch.get_num_threads() > 2:
                    torch.set_num_threads(2)
                try:
                    if torch.get_num_interop_threads() > 2:
                        torch.set_num_interop_threads(2)
                except RuntimeError:
                    # Inter-op can only be configured before the first work.
                    _log.debug("PyTorch inter-op 线程池已初始化，保留现有设置")
                agent = laya.load(_REPO, device=cfg["device"], subfolder=_SUBFOLDERS[cfg["model"]])
            except Exception as exc:  # noqa: BLE001
                self._load_error = f"加载失败: {exc}"
                self._loaded_key = key
                _log.warning("决策模型加载失败（%s），走规则/主模型", exc)
                return False
            self._agent = agent
            self._loaded_key = key
            self._load_error = None
            _log.info(
                "决策模型已加载 %s/%s device=%s 用时 %.1fs",
                _REPO, cfg["model"], getattr(agent, "device", "?"), time.perf_counter() - started,
            )
            return True

    def preload(self) -> bool:
        """启动时在后台线程调，把首次几秒的加载提前。未开启开关直接返回 False。"""
        if not is_enabled():
            return False
        return self._ensure_loaded()

    def unload(self) -> None:
        with self._lock:
            self._agent = None
            self._loaded_key = None
            self._load_error = None

    @property
    def loaded(self) -> bool:
        with self._lock:
            return self._agent is not None

    @property
    def load_error(self) -> Optional[str]:
        with self._lock:
            return self._load_error

    # ---- 推理 ----
    def decide(
        self,
        state: Any,
        questions: dict[str, dict[str, Any]],
        *,
        scene: str = "",
        force: bool = False,
    ) -> Optional[dict[str, Any]]:
        """返回 {qid: answer} 或 None（不可用/失败）。

        answer 形状与 Laya 一致：
          choice → {"choice": str, "probabilities": {...}, "confidence": float}
          score  → {"score": float, "probabilities": {...}, "confidence": float}
          noul   → {"noul": float(为真概率), "confidence": float}
        `force=True` 跳过开关检查（冒烟脚本 / 对比实验用）。
        """
        if not questions:
            return None
        if not force and not is_enabled():
            return None
        if not self._ensure_loaded():
            return None
        clipped = _clip_state(state, _STATE_CLIP)
        started = time.perf_counter()
        try:
            with self._lock:
                result = self._agent.predict(clipped, questions)
        except Exception as exc:  # noqa: BLE001
            _log.warning("决策推理失败（%s）: %s", scene or "?", exc)
            return None
        elapsed_ms = (time.perf_counter() - started) * 1000
        answers = result.get("answers") if isinstance(result, dict) else None
        if not isinstance(answers, dict):
            return None
        self._append_log(scene, clipped, questions, answers, elapsed_ms)
        return answers

    def _append_log(
        self, scene: str, state: Any, questions: dict, answers: dict, elapsed_ms: float
    ) -> None:
        if not load_decision_config()["log"]:
            return
        record = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "scene": scene,
            "state": _clip_state(state, _LOG_STATE_CLIP),
            "questions": {
                qid: {"type": q.get("type"), "instructions": q.get("instructions")}
                for qid, q in questions.items()
            },
            "answers": {
                qid: {k: v for k, v in a.items() if k in ("choice", "score", "noul", "confidence")}
                for qid, a in answers.items()
                if isinstance(a, dict)
            },
            "ms": round(elapsed_ms, 1),
        }
        try:
            path = _decisions_log_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            with self._log_lock, path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError as exc:
            _log.debug("决策日志写入失败: %s", exc)


_engine: Optional[DecisionEngine] = None
_engine_lock = threading.Lock()


def get_engine() -> DecisionEngine:
    global _engine
    with _engine_lock:
        if _engine is None:
            _engine = DecisionEngine()
        return _engine


def decide(
    state: Any,
    questions: dict[str, dict[str, Any]],
    *,
    scene: str = "",
    force: bool = False,
) -> Optional[dict[str, Any]]:
    """模块级快捷入口，见 `DecisionEngine.decide`。"""
    return get_engine().decide(state, questions, scene=scene, force=force)


def preload_in_background() -> None:
    """Explicit opt-in helper; application startup never calls it."""
    cfg = load_decision_config()
    if not cfg['enabled'] or not cfg['preload']:
        return
    threading.Thread(target=get_engine().preload, name="decision-preload", daemon=True).start()


def reset_for_tests() -> None:
    global _engine
    with _engine_lock:
        _engine = None
