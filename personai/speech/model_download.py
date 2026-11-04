"""语音本地模型下载器。

sherpa-onnx 模型较大（识别模型 78M/234M、唤醒词模型 36M），不随便携包分发。
首次启用本地识别时按需下载到 ``.personai/speech-models/``；绝不因普通启动或
普通导入触发网络请求（遵守 development-standards.md）。

下载源为 sherpa-onnx 官方 GitHub releases（仅 HTTPS），tar.bz2 全量解压后
得到与开发机一致的模型目录结构，与 ``speech_input`` 的校验逻辑完全兼容。
"""
from __future__ import annotations

import shutil
import tarfile
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlsplit

import httpx

from personai.common.log import get_logger
from personai.config import get_personai_dir

_log = get_logger("speech.model_download")

_GH = "https://github.com/k2-fsa/sherpa-onnx/releases/download"

# 下载进度回调：progress(downloaded_bytes, total_bytes)。total 未知时为 0。
ProgressCallback = Callable[[int, int], None]


class LocalModelMissing(RuntimeError):
    """本地语音模型缺失，需先下载。key 为 MODELS 中的模型键。"""

    def __init__(self, key: str, detail: str) -> None:
        self.key = key
        super().__init__(detail)


@dataclass(frozen=True)
class ModelSpec:
    key: str
    label: str
    dir_name: str
    url: str
    # 解压后模型目录里必须存在的文件；KWS 的 encoder/decoder/joiner 按前缀匹配单独检查。
    required_files: tuple[str, ...]
    size_hint: int  # 压缩包字节数，仅用于展示
    purpose: str  # asr / kws


MODELS: dict[str, ModelSpec] = {
    "paraformer": ModelSpec(
        key="paraformer",
        label="本地识别模型（Paraformer）",
        dir_name="sherpa-onnx-paraformer-zh-2023-09-14",
        url=f"{_GH}/asr-models/sherpa-onnx-paraformer-zh-2023-09-14.tar.bz2",
        required_files=("tokens.txt", "model.int8.onnx"),
        size_hint=234 * 1024 * 1024,
        purpose="asr",
    ),
    "zipformer": ModelSpec(
        key="zipformer",
        label="本地识别模型（流式 Zipformer）",
        dir_name="sherpa-onnx-streaming-zipformer-zh-14M-2023-02-23",
        url=f"{_GH}/asr-models/sherpa-onnx-streaming-zipformer-zh-14M-2023-02-23.tar.bz2",
        required_files=(
            "tokens.txt",
            "encoder-epoch-99-avg-1.int8.onnx",
            "decoder-epoch-99-avg-1.int8.onnx",
            "joiner-epoch-99-avg-1.int8.onnx",
        ),
        size_hint=78 * 1024 * 1024,
        purpose="asr",
    ),
    "kws": ModelSpec(
        key="kws",
        label="唤醒词模型（KWS）",
        dir_name="sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01",
        url=f"{_GH}/kws-models/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01.tar.bz2",
        required_files=("tokens.txt",),
        size_hint=36 * 1024 * 1024,
        purpose="kws",
    ),
}

# ── 模块级状态：进度与并发保护 ──
_state_lock = threading.RLock()
_progress: dict[str, dict] = {}  # key -> {state, downloaded, total, error}
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock_for(key: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def _models_dir() -> Path:
    return get_personai_dir() / "speech-models"


def _cache_dir() -> Path:
    return get_personai_dir() / "speech-cache"


def _spec(key: str) -> ModelSpec:
    try:
        return MODELS[key]
    except KeyError:
        raise ValueError(f"未知语音模型：{key}") from None


def _set_progress(key: str, **changes) -> None:
    with _state_lock:
        _progress.setdefault(key, {"state": "idle", "downloaded": 0, "total": 0, "error": ""})
        _progress[key].update(changes)


def _kws_complete(spec: ModelSpec, path: Path) -> bool:
    """KWS 模型完整性：tokens.txt + encoder/decoder/joiner 各至少一个。"""
    if not (path / "tokens.txt").is_file():
        return False
    for prefix in ("encoder", "decoder", "joiner"):
        if not any(path.glob(f"{prefix}*.onnx")):
            return False
    return True


def is_model_complete(key: str) -> bool:
    """模型目录是否已完整就绪。"""
    spec = _spec(key)
    path = _models_dir() / spec.dir_name
    if not path.is_dir():
        return False
    if spec.purpose == "kws":
        return _kws_complete(spec, path)
    return all((path / name).is_file() for name in spec.required_files)


def local_model_status() -> dict:
    """全部语音模型的状态快照，供设置页与 UI 展示。"""
    result = {}
    with _state_lock:
        progress = {k: dict(v) for k, v in _progress.items()}
    for key, spec in MODELS.items():
        complete = is_model_complete(key)
        state = progress.get(key, {})
        running = state.get("state") == "downloading"
        result[key] = {
            "key": key,
            "label": spec.label,
            "sizeHint": spec.size_hint,
            "purpose": spec.purpose,
            "ready": complete,
            "downloading": running,
            "downloaded": state.get("downloaded", 0),
            "total": state.get("total", 0),
            "error": state.get("error", ""),
        }
    return result


def _assert_https(url: str) -> None:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("模型下载地址必须为 HTTPS。")
    # 拒绝带账号密码/fragment 的地址，避免泄露凭据。
    if parsed.username or parsed.password or parsed.fragment:
        raise ValueError("模型下载地址不得包含账号密码或 fragment。")


def _download_once(url: str, dest: Path, progress: Optional[ProgressCallback],
                   should_stop: Callable[[], bool]) -> None:
    """单次下载；dest 已存在时用 Range 断点续传。"""
    timeout = httpx.Timeout(30.0, read=180.0)
    headers = {"User-Agent": "PersonAI-Speech-Model/1"}
    resume_from = dest.stat().st_size if dest.exists() else 0
    if resume_from > 0:
        headers["Range"] = f"bytes={resume_from}-"
    with httpx.stream("GET", url, follow_redirects=True, timeout=timeout,
                      headers=headers) as resp:
        if resp.status_code == 206:
            mode, done = "ab", resume_from
        elif resp.status_code == 200:
            mode, done = "wb", 0
        else:
            resp.raise_for_status()
        total = done
        length = resp.headers.get("content-length")
        if length and length.isdigit():
            total = done + int(length)
        with dest.open(mode) as handle:
            for chunk in resp.iter_bytes(chunk_size=1 << 16):
                if should_stop():
                    raise LocalModelMissing("cancelled", "下载已取消。")
                handle.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)


def _download_archive(url: str, dest: Path, progress: Optional[ProgressCallback], should_stop: Callable[[], bool]) -> None:
    """下载并支持断点续传重试；同一次调用内最多尝试 3 次。"""
    _assert_https(url)
    last_error: Optional[Exception] = None
    for attempt in range(1, 4):
        if should_stop():
            raise LocalModelMissing("cancelled", "下载已取消。")
        try:
            _download_once(url, dest, progress, should_stop)
            return
        except LocalModelMissing:
            raise
        except (httpx.HTTPError, OSError) as exc:
            last_error = exc
            if attempt < 3:
                _log.warning("模型下载中断，%.0f 秒后重试（%d/3）：%s", 2.0 * attempt, attempt, exc)
                time.sleep(2.0 * attempt)
    raise RuntimeError("无法下载语音模型，请检查网络后重试。") from last_error


def _safe_members(archive: Path):
    """列出 tar 成员，拒绝绝对路径与 ``..`` 穿越。"""
    with tarfile.open(archive, "r:bz2") as tar:
        for member in tar.getmembers():
            parts = Path(member.name).parts
            if member.name.startswith("/") or ".." in parts:
                raise RuntimeError("模型包结构异常，已中止解压。")
            yield member


def _extract_archive(archive: Path, dest: Path) -> Path:
    """解压 tar.bz2 到 dest，返回唯一的顶层目录。"""
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:bz2") as tar:
        tar.extractall(dest, members=list(_safe_members(archive)))
    dirs = [p for p in dest.iterdir() if p.is_dir()]
    if len(dirs) != 1:
        raise RuntimeError("模型包未包含唯一顶层目录，请重新下载。")
    return dirs[0]


def download_local_model(key: str, progress: Optional[ProgressCallback] = None,
                         should_stop: Optional[Callable[[], bool]] = None) -> dict:
    """下载并安装指定语音模型。幂等：已就绪则直接返回。"""
    spec = _spec(key)
    stop = should_stop or (lambda: False)
    models_dir = _models_dir()
    target = models_dir / spec.dir_name

    if is_model_complete(key):
        _set_progress(key, state="ready", error="")
        return {"key": key, "ready": True}

    with _lock_for(key):
        if is_model_complete(key):
            _set_progress(key, state="ready", error="")
            return {"key": key, "ready": True}

        cache = _cache_dir()
        cache.mkdir(parents=True, exist_ok=True)
        archive_tmp = cache / f"{spec.dir_name}.tar.bz2.download"
        extract_tmp = cache / f".extract-{spec.dir_name}-{uuid.uuid4().hex[:8]}"
        staged = models_dir / f".staging-{spec.dir_name}-{uuid.uuid4().hex[:8]}"

        def report(done: int, total: int) -> None:
            _set_progress(key, state="downloading", downloaded=done, total=total, error="")

        _set_progress(key, state="downloading", downloaded=0, total=spec.size_hint, error="")
        try:
            _log.info("开始下载语音模型 %s（约 %.0f MB）", spec.label, spec.size_hint / 1024 / 1024)
            _download_archive(spec.url, archive_tmp, report, stop)
            if stop():
                raise LocalModelMissing("cancelled", "下载已取消。")
            _log.info("模型 %s 下载完成，开始解压", spec.key)
            top = _extract_archive(archive_tmp, extract_tmp)
            models_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(top), str(staged))
            if target.exists():
                shutil.rmtree(str(target), ignore_errors=True)
            staged.rename(target)
            _log.info("模型 %s 已就绪：%s", spec.key, target)
            _set_progress(key, state="ready", downloaded=spec.size_hint, total=spec.size_hint, error="")
            return {"key": key, "ready": True}
        except Exception as exc:
            message = str(exc) if isinstance(exc, (ValueError, RuntimeError, OSError)) else "模型下载失败，请查看日志。"
            _log.warning("模型 %s 下载失败：%s", spec.key, message)
            _set_progress(key, state="error", error=message)
            raise
        finally:
            archive_tmp.unlink(missing_ok=True)
            shutil.rmtree(str(extract_tmp), ignore_errors=True)
            shutil.rmtree(str(staged), ignore_errors=True)


def ensure_local_model(key: str, progress: Optional[ProgressCallback] = None,
                       should_stop: Optional[Callable[[], bool]] = None) -> dict:
    """确保模型就绪；已就绪则零开销返回。缺模型时触发下载。"""
    if is_model_complete(key):
        return {"key": key, "ready": True}
    return download_local_model(key, progress=progress, should_stop=should_stop)


def ensure_asr_model(progress: Optional[ProgressCallback] = None,
                     should_stop: Optional[Callable[[], bool]] = None) -> dict:
    """确保至少一个本地识别模型就绪（优先 paraformer，其次 zipformer）。"""
    for key in ("paraformer", "zipformer"):
        if is_model_complete(key):
            return {"key": key, "ready": True}
    # 两个都没有：优先下载默认模型 paraformer。
    return download_local_model("paraformer", progress=progress, should_stop=should_stop)
