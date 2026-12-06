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
_REMOTE_SECRET_ID = "remote-decision"


def _secret_store(root: Optional[Path] = None):
    from personai.common.secret_store import ProviderSecretStore

    base = Path(root) if root is not None else get_personai_dir()
    return ProviderSecretStore(base / "decision-secrets.json", service="PersonAI Decision")


def has_remote_api_key(*, root: Optional[Path] = None) -> bool:
    try:
        return _REMOTE_SECRET_ID in _secret_store(root).encrypted_ids()
    except Exception:  # noqa: BLE001
        return False


def load_remote_api_key(*, root: Optional[Path] = None) -> str:
    from personai.common.secret_store import SecretStoreError

    try:
        values, _ = _secret_store(root).load_all()
        return str(values.get(_REMOTE_SECRET_ID) or "")
    except SecretStoreError:
        return ""


def save_remote_api_key(credential: Optional[str], *, clear: bool = False) -> None:
    from personai.common.secret_store import SecretStoreError

    if credential is None and not clear:
        return
    store = _secret_store()
    next_val = "" if clear else str(credential or "").strip()
    if not store.available:
        if next_val:
            raise SecretStoreError("安全密钥存储不可用，无法保存决策模型密钥。")
        return
    store.update({_REMOTE_SECRET_ID: next_val}, valid_ids={_REMOTE_SECRET_ID}, preserve_ids=set())


def normalize_decision_url(raw_url: str) -> str:
    from urllib.parse import urlsplit, urlunsplit

    value = (raw_url or "").strip().rstrip("/")
    if not value:
        return ""
    for suffix in ("/decisions", "/chat/completions", "/completions", "/messages", "/responses"):
        if value.lower().endswith(suffix):
            value = value[: -len(suffix)].rstrip("/")
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("决策 API 地址须以 http:// 或 https:// 开头")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("请输入不含凭据或参数的 HTTP(S) 接口地址")
    path = parsed.path.rstrip("/")
    if not path:
        path = "/v1"
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


DECISION_PROTOCOLS = ("decisions", "openai", "openai-responses", "anthropic")


def _infer_protocol(raw_proto: str, base_url: str, remote_model: str) -> str:
    proto = (raw_proto or "").strip().lower()
    url_low = (base_url or "").lower()
    model_low = (remote_model or "").lower()
    # Auto-detect native /v1/decisions gateways (e.g. emrank.tech, jev, clcf, laya)
    # when upgrading from an older config that had no explicit protocol field.
    if not proto:
        if any(k in url_low for k in ("emrank", "/decisions", "systemone")) or any(
            k in model_low for k in ("jev", "clcf", "decision", "laya")
        ):
            return "decisions"
        if base_url and remote_model:
            return "decisions"
        return "decisions"
    if proto == "openai" and (
        "emrank.tech" in url_low
        or url_low.endswith("/decisions")
        or any(k in model_low for k in ("commandcode/jev", "jev-", "cloudflare/clcf", "luna-decision"))
    ):
        return "decisions"
    return proto if proto in DECISION_PROTOCOLS else "decisions"


def load_decision_config() -> dict[str, Any]:
    cfg = load_app_config().get("decision")
    cfg = cfg if isinstance(cfg, dict) else {}
    model = str(cfg.get("model") or _DEFAULT_MODEL).strip().lower()
    if model not in _SUBFOLDERS:
        model = _DEFAULT_MODEL
    device = str(cfg.get("device") or "auto").strip().lower()
    raw_mode = str(cfg.get("mode") or "").strip().lower()
    remote_base_url = str(cfg.get("remoteBaseUrl") or "").strip()
    remote_model = str(cfg.get("remoteModel") or "").strip()
    remote_protocol = _infer_protocol(str(cfg.get("remoteProtocol") or ""), remote_base_url, remote_model)
    if raw_mode not in {"off", "local", "remote"}:
        if remote_base_url and remote_model:
            raw_mode = "remote"
        elif cfg.get("enabled") is True and available():
            raw_mode = "local"
        else:
            raw_mode = "off"
    override = os.environ.get("PERSONAI_DECISION_ENABLED", "").strip().lower()
    enabled = override not in ("0", "false", "off", "no")
    return {
        "enabled": enabled,
        "mode": raw_mode,
        "model": model,
        "device": None if device in ("", "auto") else device,
        "remoteBaseUrl": remote_base_url,
        "remoteModel": remote_model,
        "remoteProtocol": remote_protocol,
        "log": bool(cfg.get("log", True)),
        "preload": bool(cfg.get("preload", False)),
    }


def save_decision_settings(
    *,
    mode: str,
    remote_base_url: str = "",
    remote_model: str = "",
    remote_protocol: str = "decisions",
    local_model: str = _DEFAULT_MODEL,
) -> dict[str, Any]:
    from personai.common import settings_store

    norm_mode = mode if mode in {"off", "local", "remote"} else "off"
    norm_local = local_model if local_model in _SUBFOLDERS else _DEFAULT_MODEL
    norm_proto = remote_protocol if remote_protocol in DECISION_PROTOCOLS else "decisions"
    app_cfg = load_app_config()
    prev = app_cfg.get("decision")
    prev = dict(prev) if isinstance(prev, dict) else {}
    prev.update(
        {
            "mode": norm_mode,
            "model": norm_local,
            "remoteBaseUrl": remote_base_url.strip(),
            "remoteModel": remote_model.strip(),
            "remoteProtocol": norm_proto,
        }
    )
    app_cfg["decision"] = prev
    settings_store.save_app_config(app_cfg)
    return load_decision_config()


def _normalize_answers(raw_answers: Any) -> Optional[dict[str, dict[str, Any]]]:
    if not isinstance(raw_answers, dict) or not raw_answers:
        return None
    normalized: dict[str, dict[str, Any]] = {}
    for qid, val in raw_answers.items():
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            normalized[str(qid)] = {"type": "noul", "noul": float(val)}
            continue
        if not isinstance(val, dict):
            continue
        item = dict(val)
        if "noul" not in item:
            for alt in ("probability", "prob", "yes", "true", "value"):
                cand = item.get(alt)
                if isinstance(cand, (int, float)) and not isinstance(cand, bool):
                    item["noul"] = float(cand)
                    break
        normalized[str(qid)] = item
    return normalized or None


def decide_remote(
    state: Any,
    questions: dict[str, dict[str, Any]],
    *,
    base_url: str,
    model: str,
    api_key: str = "",
    scene: str = "",
    timeout: float = 15.0,
) -> tuple[dict[str, dict[str, Any]], str]:
    """Call a native `POST {base_url}/decisions` System-One endpoint (e.g. EMRank Jev / CLCF / Laya).

    Returns `(answers, served_model)` or raises `ProviderHTTPError` / `httpx.HTTPError` / `ValueError`.
    """
    from personai.metrics.usage import Usage, estimate_text_tokens, parse_usage, record
    from personai.providers.provider_protocols import ProviderHTTPError
    from personai.providers.provider_transport import post as _http_post

    if not questions:
        raise ValueError("questions 不能为空")
    clean_url = normalize_decision_url(base_url)
    clean_model = (model or "").strip()
    if not clean_url or not clean_model:
        raise ValueError("请填写决策 API 地址与模型 ID")

    clipped = _clip_state(state, _STATE_CLIP)
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {
        "model": clean_model,
        "state": clipped,
        "questions": questions,
    }
    started = time.perf_counter()
    resp = _http_post(f"{clean_url}/decisions", headers=headers, json=payload, timeout=timeout)
    if resp.status_code >= 400:
        raise ProviderHTTPError(resp.status_code, resp.text)
    data = resp.json()
    if not isinstance(data, dict):
        raise ValueError("服务未返回有效的 /v1/decisions JSON 对象")
    if data.get("error"):
        raise ValueError("上游决策网关返回错误状态，请检查模型名与权限")
    raw_answers = data.get("answers")
    if raw_answers is None and isinstance(data.get("data"), dict):
        raw_answers = data["data"].get("answers")
    answers = _normalize_answers(raw_answers)
    if not answers:
        raise ValueError("服务未返回 answers 字段，请确认该模型为「决策」类型（支持 POST /v1/decisions）")

    elapsed_ms = (time.perf_counter() - started) * 1000
    served = str(data.get("model") or clean_model)
    try:
        measured = parse_usage(data.get("usage"))
        if measured is None:
            raw_prompt = json.dumps({"state": clipped, "questions": questions}, ensure_ascii=False)
            measured = Usage(prompt_tokens=estimate_text_tokens(raw_prompt), completion_tokens=8, estimated=True)
        record(
            measured,
            provider_id="standalone-decision",
            provider_name="独立决策模型",
            model=clean_model,
            served_model=served,
            source=scene or "decision",
            streamed=False,
            status="ok",
            latency_ms=elapsed_ms,
        )
    except Exception:  # noqa: BLE001
        _log.debug("记录决策用量失败", exc_info=True)

    get_engine()._append_log(scene or "remote_decision", clipped, questions, answers, elapsed_ms)
    return answers, served


def resolve_remote_decision_config():
    """Return a standalone chat `ModelConfig` ONLY when `mode == 'remote'` uses a chat protocol."""
    from personai.providers.model_config import ModelConfig

    cfg = load_decision_config()
    if cfg["mode"] != "remote" or cfg["remoteProtocol"] == "decisions":
        return None
    base_url = cfg["remoteBaseUrl"]
    model = cfg["remoteModel"]
    if not base_url or not model:
        return None
    return ModelConfig(
        base_url=base_url,
        api_key=load_remote_api_key(),
        model=model,
        temperature=0.1,
        provider_id="standalone-decision",
        provider_name="独立决策模型",
        protocol=cfg["remoteProtocol"],
        supports_tools=False,
    )


def status_text() -> str:
    cfg = load_decision_config()
    if cfg["mode"] == "remote":
        if cfg["remoteBaseUrl"] and cfg["remoteModel"]:
            proto_note = "/v1/decisions 原生决策协议" if cfg["remoteProtocol"] == "decisions" else f"{cfg['remoteProtocol']} 对话协议"
            return f"当前使用独立远程决策模型：{cfg['remoteModel']}（{proto_note}，不混入语言模型列表）。"
        return "远程决策模型尚未填完接口地址或模型 ID。"
    if cfg["mode"] == "local":
        if not cfg["enabled"]:
            return "本地 Laya 决策引擎已被环境变量 PERSONAI_DECISION_ENABLED 临时禁用。"
        if available():
            return f"当前使用本地 Laya 决策引擎（{cfg['model']}），零 Token 离线运行。"
        return "已选本地 Laya 决策引擎，但当前环境未安装 laya / PyTorch，运行时将自动回退默认语言模型。"
    return "当前未单独配置决策模型；群聊潜水插话与技能审查将按需复用默认语言模型。"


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

    没有设置开关（0020）；只有显式调用才会加载。模型加载失败（没装 torch/laya、
    权重下载失败、显存不够…）时 decide() 返回 None，调用方降级。环境变量
    PERSONAI_DECISION_ENABLED=0 强制关闭。每次推理写一行 JSONL 到 logs/decisions.jsonl，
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
        """在后台线程调，把首次几秒的加载提前。被环境变量强制关闭时返回 False。"""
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
        `force=True` 跳过环境变量的强制关闭（冒烟脚本 / 对比实验用）。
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
    """模块级快捷入口：优先走独立远程 `/v1/decisions` 决策网关，否则走本地 `DecisionEngine.decide`。"""
    cfg = load_decision_config()
    if (
        cfg["mode"] == "remote"
        and cfg["remoteProtocol"] == "decisions"
        and cfg["remoteBaseUrl"]
        and cfg["remoteModel"]
    ):
        try:
            answers, _ = decide_remote(
                state,
                questions,
                base_url=cfg["remoteBaseUrl"],
                model=cfg["remoteModel"],
                api_key=load_remote_api_key(),
                scene=scene,
            )
            return answers
        except Exception as exc:  # noqa: BLE001
            _log.warning("远程 /v1/decisions 决策调用失败（%s）: %s", scene or "?", exc)
            return None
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
