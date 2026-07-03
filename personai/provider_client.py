"""模型 provider 解析与聊天补全。

配置解析优先级（与 Electron 版同构，复用同一份 .personai/ 配置文件）：
  1) .personai/model-providers.json 里按以下顺序选 providerId：
     a) 模式特定（mode-state.json 的 workProviderId / companionProviderId）；
     b) 全局默认（app-config.json 的 selectedProviderId）；
     c) 第一个 enabled 的 provider。
  2) 全部失败回退到环境变量（AI_BASE_URL / AI_API_KEY / AI_MODEL 等）。

用 httpx 同步发请求（PyQt 主循环之外用线程调用），非流式 + SSE 流式都支持。
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from typing import Iterable, Literal, Optional

import httpx

from .config import get_personai_dir

from .log import get_logger

_log = get_logger("provider_client")

Mode = Literal["work", "companion", "default"]

# 重试策略:只对「请求确定没送达服务器」的错误重试——连接建立、连接池等待阶段
# 失败时补全绝不会产生。ReadTimeout/ReadError/RemoteProtocolError 等发生时请求
# 可能已抵达并被处理,而 /chat/completions 是非幂等 POST(盲目重试会重复补全甚至
# 重复计费),故一律不重试。测试连接按钮传 retries=0,保持探测即时。
_RETRIABLE_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
_DEFAULT_RETRIES = 2            # 首次尝试之外最多再重试 2 次(共 3 次)
_RETRY_BACKOFF_SECONDS = 0.5    # 线性退避:第 n 次重试前等 0.5 * n 秒
_RETRY_SLEEP_SLICE = 0.1        # 退避睡眠切片:每 0.1s 醒来查一次 should_stop


def _interruptible_sleep(seconds: float, should_stop) -> bool:
    """分片睡眠,期间可被 should_stop 打断。返回是否已被取消。

    退避不能用整段 time.sleep:用户在退避期间点了取消,不该等满再重试。
    每个切片前查一次,睡满后再查一次(否则最后一个切片内的取消会漏掉)。
    """
    slept = 0.0
    while slept < seconds:
        if should_stop and should_stop():
            return True
        time.sleep(min(_RETRY_SLEEP_SLICE, seconds - slept))
        slept += _RETRY_SLEEP_SLICE
    return bool(should_stop and should_stop())

_MODE_ENV = {
    "work": {
        "baseUrl": ("WORK_MODE_BASE_URL", "AI_BASE_URL"),
        "apiKey": ("WORK_MODE_API_KEY", "AI_API_KEY"),
        "model": ("WORK_MODE_MODEL", "AI_MODEL"),
        "temperature": ("WORK_MODE_TEMPERATURE", "AI_TEMPERATURE"),
    },
    "companion": {
        "baseUrl": ("COMPANION_MODE_BASE_URL", "AI_BASE_URL"),
        "apiKey": ("COMPANION_MODE_API_KEY", "AI_API_KEY"),
        "model": ("COMPANION_MODE_MODEL", "AI_MODEL"),
        "temperature": ("COMPANION_MODE_TEMPERATURE", "AI_TEMPERATURE"),
    },
}


def _redact(secret: str) -> str:
    """把密钥脱敏成可安全写日志的占位:只保留「是否已设置」,不泄漏内容。

    personai.log 是打包后用户报 bug 会附带的文件;这两个 dataclass 一旦被日志
    或未捕获异常的 traceback 带上,默认 repr 会打印 api_key 明文。自定义 repr
    堵住这条路(dataclass 不覆盖类内显式定义的 __repr__,__eq__ 等不受影响)。
    """
    return "<set>" if secret else "<empty>"


@dataclass
class ModelConfig:
    base_url: str
    api_key: str
    model: str
    temperature: float

    def __repr__(self) -> str:
        return (
            f"ModelConfig(base_url={self.base_url!r}, api_key={_redact(self.api_key)}, "
            f"model={self.model!r}, temperature={self.temperature!r})"
        )


@dataclass
class Provider:
    id: str
    name: str
    base_url: str
    api_key: str
    model: str
    temperature: float
    enabled: bool

    def __repr__(self) -> str:
        return (
            f"Provider(id={self.id!r}, name={self.name!r}, base_url={self.base_url!r}, "
            f"api_key={_redact(self.api_key)}, model={self.model!r}, "
            f"temperature={self.temperature!r}, enabled={self.enabled!r})"
        )


# ---------- 配置文件读取 ----------

def _read_json(name: str, default):
    path = get_personai_dir() / name
    try:
        return json.loads(path.read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def load_providers() -> list[Provider]:
    """读 .personai/model-providers.json；文件缺失返回空（调用方回退 env）。"""
    data = _read_json("model-providers.json", [])
    if not isinstance(data, list):
        return []
    out: list[Provider] = []
    for p in data:
        if not isinstance(p, dict):
            continue
        out.append(
            Provider(
                id=p.get("id", ""),
                name=p.get("name", p.get("id", "")),
                base_url=p.get("baseUrl", ""),
                api_key=p.get("apiKey", ""),
                model=p.get("model", ""),
                temperature=float(p.get("temperature", 0.7)),
                enabled=bool(p.get("enabled", True)),
            )
        )
    return out


def _get_active_provider(
    providers: Iterable[Provider], selected_id: Optional[str]
) -> Optional[Provider]:
    """selectedId 命中且 enabled → 它；否则第一个 enabled；否则 None。"""
    pros = list(providers)
    if not pros:
        return None
    if selected_id:
        for p in pros:
            if p.id == selected_id and p.enabled:
                return p
    for p in pros:
        if p.enabled:
            return p
    return None


def _resolve_id_from_files(mode: Mode) -> Optional[str]:
    """按模式从 mode-state.json 取 providerId，回退到 app-config 的 selectedProviderId。"""
    if mode in ("work", "companion"):
        ms = _read_json("mode-state.json", {})
        key = "workProviderId" if mode == "work" else "companionProviderId"
        if isinstance(ms, dict) and ms.get(key):
            return ms[key]
    app = _read_json("app-config.json", {})
    if isinstance(app, dict):
        return app.get("selectedProviderId")
    return None


# ---------- 解析入口 ----------

def _from_env(mode: Mode) -> ModelConfig:
    """从环境变量解析；字段缺失抛错（与旧版一致）。"""
    if mode in _MODE_ENV:
        keys = _MODE_ENV[mode]
    else:
        keys = {
            "baseUrl": ("AI_BASE_URL",),
            "apiKey": ("AI_API_KEY",),
            "model": ("AI_MODEL",),
            "temperature": ("AI_TEMPERATURE",),
        }

    def first(env_keys, default=None):
        for k in env_keys:
            v = os.environ.get(k)
            if v:
                return v
        return default

    base_url = first(keys["baseUrl"])
    api_key = first(keys["apiKey"])
    model = first(keys["model"])
    temp_raw = first(keys["temperature"])
    temperature = float(temp_raw or "0.7")

    if not base_url:
        raise ValueError("Missing AI_BASE_URL.")
    if not api_key:
        raise ValueError("Missing AI_API_KEY.")
    if not model:
        raise ValueError("Missing AI_MODEL.")
    return ModelConfig(base_url, api_key, model, temperature)


def resolve_model_config(mode: Mode = "default") -> ModelConfig:
    """解析当前生效配置：先 saved providers，失败回退 env。"""
    try:
        providers = load_providers()
        if providers:
            selected_id = _resolve_id_from_files(mode)
            active = _get_active_provider(providers, selected_id)
            if active and active.base_url and active.api_key and active.model:
                return ModelConfig(
                    active.base_url, active.api_key, active.model, active.temperature
                )
    except Exception as e:  # 读取失败静默回退 env，不阻塞
        _log.warning(f"读配置失败，回退 env: {e}")
    return _from_env(mode)


def resolve_model_config_by_id(provider_id: Optional[str]) -> Optional[ModelConfig]:
    """按指定 providerId 解析配置；找不到/缺字段返回 None（调用方决定回退）。

    多 AI 讨论里每个成员可挂不同模型，靠这个按 id 取各自的 provider。
    provider_id 为空表示「用默认配置」，由调用方处理。
    """
    if not provider_id:
        return None
    try:
        for p in load_providers():
            if p.id == provider_id and p.base_url and p.api_key and p.model:
                return ModelConfig(p.base_url, p.api_key, p.model, p.temperature)
    except Exception as e:  # noqa: BLE001
        _log.warning(f"按 id 解析配置失败: {e}")
    return None


# ---------- 聊天补全 ----------

def _post_with_retry(
    url: str, headers: dict, payload: dict, timeout: float, retries: int, should_stop=None
) -> httpx.Response:
    """发 POST;仅在连接阶段失败(请求没送达)时退避重试,守住 POST 非幂等。

    should_stop 给定时,退避期间被取消就立刻抛出当前连接错误,不等满也不再重试。
    """
    attempts = max(0, retries) + 1
    for attempt in range(1, attempts + 1):
        try:
            return httpx.post(url, headers=headers, json=payload, timeout=timeout)
        except _RETRIABLE_ERRORS as e:
            if attempt >= attempts:
                raise
            _log.warning("连接失败,准备第 %d/%d 次重试:%s", attempt, attempts - 1, e)
            if _interruptible_sleep(_RETRY_BACKOFF_SECONDS * attempt, should_stop):
                raise  # 退避期间被取消:放弃重试,向上抛原始连接错误
    raise AssertionError("unreachable")  # 循环要么 return 要么 raise


def complete_chat(
    messages: list[dict],
    mode: Mode = "default",
    *,
    config: Optional[ModelConfig] = None,
    max_tokens: Optional[int] = None,
    timeout: float = 30.0,
    retries: int = _DEFAULT_RETRIES,
    should_stop=None,
) -> str:
    """非流式聊天补全。返回助手回复文本。

    config 显式给定时用它（多 AI 讨论里每个成员挂各自模型）；否则按 mode 解析。
    retries：仅对连接阶段失败重试(见 _RETRIABLE_ERRORS)；0 表示只试一次。
    should_stop：给定时,退避期间被取消就放弃重试并抛出连接错误。
    """
    cfg = config or resolve_model_config(mode)
    url = cfg.base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": cfg.model,
        "messages": messages,
        "temperature": cfg.temperature,
        "stream": False,
    }
    if max_tokens is not None and max_tokens > 0:
        payload["max_tokens"] = int(max_tokens)
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {cfg.api_key}",
    }
    resp = _post_with_retry(url, headers, payload, timeout, retries, should_stop)
    if resp.status_code >= 400:
        raise RuntimeError(f"Provider request failed: {resp.status_code} {resp.text}")
    body = resp.text
    # 个别兼容端点会无视 stream:false 返回 SSE，做一次兜底
    if body.lstrip().startswith("data:"):
        return _parse_sse(body)
    data = resp.json()
    content = data["choices"][0]["message"]["content"]
    if not isinstance(content, str) or not content:
        raise RuntimeError("Provider response did not include assistant content.")
    return content


def test_connection(config: ModelConfig, *, timeout: float = 15.0) -> tuple[bool, str]:
    """用给定配置发一个最小请求，验证能否连上。返回 (是否成功, 提示信息)。

    给「模型设置」的测试连接按钮用：填完表单不必先保存、也不必去聊天，
    就能知道 base_url / api_key / model 这套配置是否真能打通。
    缺字段、网络错误、鉴权失败、模型不存在都会被归类成可读提示。
    """
    if not config.base_url:
        return False, "缺少 Base URL"
    if not config.model:
        return False, "缺少模型名"
    try:
        # retries=0:测试连接是即时探测,用户在等结论,不做退避重试拖慢反馈
        reply = complete_chat(
            [{"role": "user", "content": "ping"}],
            config=config,
            timeout=timeout,
            retries=0,
        )
    except httpx.TimeoutException:
        return False, f"连接超时（>{timeout:.0f}s），检查 Base URL 或网络"
    except httpx.ConnectError:
        return False, "无法连接到 Base URL，检查地址/端口是否正确、服务是否启动"
    except RuntimeError as e:
        msg = str(e)
        if "401" in msg or "403" in msg:
            return False, "鉴权失败（401/403），检查 API Key"
        if "404" in msg:
            return False, "端点或模型不存在（404），检查 Base URL 与模型名"
        return False, msg
    except Exception as e:  # noqa: BLE001
        return False, f"出错：{e}"
    snippet = (reply or "").strip().replace("\n", " ")[:40]
    return True, f"连接成功，模型已回复：{snippet}"


def _parse_sse(body: str) -> str:
    full = []
    for line in body.splitlines():
        if not line.startswith("data:"):
            continue
        payload = line[len("data:"):].strip()
        if payload == "[DONE]":
            break
        try:
            chunk = json.loads(payload)
            delta = chunk.get("choices", [{}])[0].get("delta", {}).get("content", "")
            if delta:
                full.append(delta)
        except json.JSONDecodeError:
            continue
    text = "".join(full)
    if not text:
        raise RuntimeError("Provider SSE response did not include content.")
    return text


def stream_chat(
    messages: list[dict],
    mode: Mode = "default",
    *,
    config: Optional[ModelConfig] = None,
    on_delta=None,
    should_stop=None,
    max_tokens: Optional[int] = None,
    timeout: float = 30.0,
    retries: int = _DEFAULT_RETRIES,
) -> str:
    """流式聊天补全：每个文本片段回调 on_delta(text)，返回完整文本。

    config 显式给定时用它（多 AI 讨论里每个成员挂各自模型）；否则按 mode 解析。
    retries：仅在「连接阶段失败且还没吐出任何内容」时退避重试——一旦开始产出
    就不重试(否则会重复回调 on_delta,且服务端已在生成非幂等补全)。
    """
    cfg = config or resolve_model_config(mode)
    url = cfg.base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": cfg.model,
        "messages": messages,
        "temperature": cfg.temperature,
        "stream": True,
    }
    if max_tokens is not None and max_tokens > 0:
        payload["max_tokens"] = int(max_tokens)
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {cfg.api_key}",
    }

    attempts = max(0, retries) + 1
    for attempt in range(1, attempts + 1):
        # 每次尝试前查取消:重试前用户可能已点停,不该再开新连接产出内容
        if should_stop and should_stop():
            return ""
        collected: list[str] = []
        try:
            with httpx.stream(
                "POST", url, headers=headers, json=payload, timeout=timeout
            ) as resp:
                if resp.status_code >= 400:
                    raise RuntimeError(
                        f"Provider request failed: {resp.status_code} {resp.read().decode('utf-8', 'ignore')}"
                    )
                buffer = ""
                for chunk in resp.iter_text():
                    if should_stop and should_stop():
                        break
                    buffer += chunk
                    lines = buffer.split("\n")
                    buffer = lines.pop()
                    done = False
                    for line in lines:
                        if should_stop and should_stop():
                            done = True
                            break
                        if not line.startswith("data:"):
                            continue
                        payload_line = line[len("data:"):].strip()
                        if payload_line == "[DONE]":
                            done = True
                            break
                        try:
                            obj = json.loads(payload_line)
                        except json.JSONDecodeError:
                            continue
                        delta = obj.get("choices", [{}])[0].get("delta", {}).get("content", "")
                        if delta:
                            collected.append(delta)
                            if on_delta:
                                on_delta(delta)
                    if done:
                        break
            return "".join(collected)
        except _RETRIABLE_ERRORS as e:
            # 只有连接阶段就失败(还没产出)才重试;否则已回调过 on_delta,重试会重复
            if collected or attempt >= attempts:
                raise
            _log.warning("流式连接失败,准备第 %d/%d 次重试:%s", attempt, attempts - 1, e)
            if _interruptible_sleep(_RETRY_BACKOFF_SECONDS * attempt, should_stop):
                raise  # 退避期间被取消:放弃重试,向上抛原始连接错误
    raise AssertionError("unreachable")  # 循环要么 return 要么 raise
