"""同进程版 vision_watcher。

感知代码位于 `personai.perception.vision_watcher`，主进程直接
用一个后台 daemon 线程跑「截图 → 变化检测 → 调 vision API → 写 vision-context.json」
循环。消费端（context_provider）按新鲜度门读这个文件注入提示词。

为什么用线程而非 code_watcher 那样的 QTimer：vision 一帧要截图 + 一次会阻塞
最长 30s 的 HTTP 调用，绝不能压在 Qt 主线程上。所以这里自己起线程，用
threading.Event 做可被立即打断的 sleep（停止/重启时不必干等一个间隔）。

隐私与免打扰：暂停时跳过截图与分析；每次截图、分析前重新检查规则。
已发出的请求无法撤回，暂停期间到达的结果丢弃。
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone, timedelta
from typing import Optional

import psutil

from ..config import atomic_write_json, get_personai_dir
from personai.common.runtime_status import now_iso, update_runtime_status
from personai.perception.vision_retry import VisionConfigurationError, classify_vision_error, vision_retry_delay

from personai.common.log import get_logger

_log = get_logger("vision_watcher_service")


def compose_ocr_summary(results: list, *, max_chars: int = 300) -> str:
    """把 OCR 文本块拼成可注入提示词的屏幕摘要。

    按屏幕阅读顺序(先上后左)排列而非置信度——摘要是给 LLM 当上下文读的,
    顺序错乱的词组比没有更糟。去重、丢单字符噪声、限长。
    """
    def _pos(r) -> tuple[int, int]:
        bbox = getattr(r, "bbox", None)
        if isinstance(bbox, tuple) and len(bbox) >= 2:
            return int(bbox[1]), int(bbox[0])
        return (0, 0)

    seen: set[str] = set()
    cleaned: list[str] = []
    for r in sorted(results, key=_pos):
        text = " ".join(str(getattr(r, "text", "")).split())
        if len(text) < 2 or text in seen:
            continue
        seen.add(text)
        cleaned.append(text)
    if not cleaned:
        return ""
    body = " / ".join(cleaned)
    if len(body) > max_chars:
        body = body[: max_chars - 1] + "…"
    return f"[屏幕文字·OCR 摘录] {body}"


class VisionWatcherService:
    def __init__(self) -> None:
        self._thread: Optional[threading.Thread] = None
        # 属于「当前一代」线程的停止旗;每次 start 都换新对象。
        # 不能复用:stop() 只等 2s 就放手,而 HTTP 调用最长 ~30s——若复用并
        # clear,阻塞中的旧线程醒来会看到「未停止」而复活,与新线程并行截图。
        # 换新后旧线程手里攥着的仍是那只已 set 的旧旗,醒来必然退出。
        self._stop_event = threading.Event()
        self._paused = threading.Event()
        self._pause_revision = 0
        self._process_started_at = psutil.Process(os.getpid()).create_time()

    def _write_status(self, **values) -> None:
        values.setdefault("paused", self._paused.is_set())
        values.setdefault("running", bool(self._thread and self._thread.is_alive() and not self._stop_event.is_set()))
        values["processId"] = os.getpid()
        values["processStartedAt"] = self._process_started_at
        try:
            update_runtime_status("vision_watcher", values)
        except Exception as e:  # noqa: BLE001
            _log.warning(f"写运行状态失败: {e}")

    # ---- 生命周期 ----

    def start(self) -> None:
        """按 sidecar-config.json 的 vision_watcher.enabled 决定是否真的启动。"""
        # 同一时刻只允许一个截图线程:启动延迟期间 restart() 可能已先起了一份,
        # 再起第二份时 stop() 只能停掉后者,前者会继续截图并请求视觉模型。
        thread = self._thread
        if thread is not None and thread.is_alive() and not self._stop_event.is_set():
            return
        # 延迟导入：未装 mss/pillow 时不影响主程序启动，只是这个功能不可用。
        try:
            from personai.perception.vision_watcher.config import load_config
        except Exception as e:  # noqa: BLE001
            _log.warning(f"配置模块加载失败，跳过屏幕感知: {e}")
            self._write_status(enabled=False, running=False, lastError=f"配置模块加载失败: {e}")
            return

        try:
            cfg = load_config()["vision_watcher"]
        except Exception as e:  # noqa: BLE001
            _log.warning(f"读取配置失败，跳过屏幕感知: {e}")
            self._write_status(enabled=False, running=False, lastError=f"读取配置失败: {e}")
            return

        if not cfg.get("enabled", False):
            self._write_status(
                enabled=False,
                running=False,
                lastError=None,
                errorCategory=None, consecutiveFailures=0, retryDelaySeconds=0, nextRetryAt=None,
                intervalSeconds=cfg.get("interval_seconds"),
                visionProviderId=cfg.get("vision_provider_id"),
            )
            return

        stop_event = threading.Event()
        self._stop_event = stop_event
        self._thread = threading.Thread(
            target=self._run,
            args=(cfg, stop_event),
            name="vision-watcher",
            daemon=True,
        )
        self._write_status(
            enabled=True,
            running=True,
            lastError=None,
            errorCategory=None, consecutiveFailures=0, retryDelaySeconds=0, nextRetryAt=None,
            intervalSeconds=cfg.get("interval_seconds"),
            visionProviderId=cfg.get("vision_provider_id"),
        )
        self._thread.start()
        _log.info("屏幕感知已启动")

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            # 后台线程是 daemon，且 sleep 用 Event.wait 可被立即打断；
            # 给一个间隔上限的余量等它收尾（HTTP 调用最长 ~30s）。
            thread.join(timeout=2.0)
        self._thread = None
        self._write_status(running=False, nextRetryAt=None, retryDelaySeconds=0)

    def restart(self) -> None:
        """设置变更后调用：停掉旧线程、按新配置重新开始。"""
        self.stop()
        self.start()

    def set_paused(self, paused: bool) -> None:
        """暂停/恢复后台截图；独立于用户保存的感知开关。"""
        if paused != self._paused.is_set():
            self._pause_revision += 1
        if paused:
            self._paused.set()
        else:
            self._paused.clear()
        self._write_status(paused=paused)

    def _capture_paused(self) -> bool:
        from personai.perception.desktop_privacy import read_desktop_privacy
        return self._paused.is_set() or read_desktop_privacy().pause_capture

    @staticmethod
    def _resolve_ocr():
        """本地 OCR 可用则返回服务实例;未装 rapidocr/加载失败返回 None。"""
        try:
            from ..perception.ocr_service import get_ocr_service
        except Exception:  # noqa: BLE001
            return None
        service = get_ocr_service()
        return None if service.load_failed else service

    # ---- 工作线程 ----

    def _run(self, cfg: dict, stop_event: threading.Event) -> None:
        from personai.perception.vision_watcher.capture import ScreenCapture
        from personai.perception.vision_watcher.summarize import find_vision_provider, generate_summary, load_model_providers, provider_missing_fields

        interval = float(cfg.get("interval_seconds", 30))
        threshold = float(cfg.get("min_change_threshold", 0.05))
        provider_id = cfg.get("vision_provider_id")
        max_size = int(cfg.get("max_image_size", 1024))

        # mss 句柄不是线程安全的：必须在本工作线程里创建。
        try:
            capturer = ScreenCapture()
        except Exception as e:  # noqa: BLE001
            msg = f"截图器初始化失败: {e}"
            _log.info(f"{msg}，停止屏幕感知")
            self._write_status(running=False, lastError=msg)
            return

        ocr_fallback_logged = False
        failures = 0
        while not stop_event.is_set():
            delay = interval
            try:
                if self._capture_paused():
                    # 暂停期间不截图、不分析，轻量轮询直到恢复或停止。
                    stop_event.wait(1.0)
                    continue

                capture_revision = self._pause_revision

                # provider 每轮重新解析：用户改了模型设置后无需重启就能生效;
                # 中途配好 apiKey 会自动从 OCR 降级切回 vision。
                provider = None
                provider_error = ""
                try:
                    providers = load_model_providers()
                    provider = find_vision_provider(providers, provider_id)
                except Exception as e:  # noqa: BLE001
                    provider_error = str(e)

                # 光「找到 provider」不等于能用:缺 apiKey 的照样会被返回,
                # 真到 generate_summary 才抛错就晚了——那时已经错过降级分支,
                # 每轮都在原地报同一个错。缺字段一律当 vision 不可用。
                if provider is not None:
                    missing = provider_missing_fields(provider)
                    if missing:
                        provider_error = f"Provider 缺少 {', '.join(missing)}"
                        provider = None

                ocr = None
                if provider is None:
                    # 未选择 provider 不代表用户同意加载大型本地模型。
                    # 旧配置缺少该字段时同样默认不启用后台 OCR。
                    if not cfg.get("ocr_fallback_enabled", False):
                        raise VisionConfigurationError()
                    ocr = self._resolve_ocr()
                    if ocr is None:
                        raise RuntimeError("OCR unavailable")
                    if not ocr_fallback_logged:
                        _log.info(
                            "vision 模型不可用(%s)，降级用本地 OCR 提取屏幕文字",
                            provider_error,
                        )
                        ocr_fallback_logged = True

                if stop_event.is_set():
                    break
                if self._capture_paused():
                    continue
                img = capturer.capture_primary_monitor()
                if self._capture_paused():
                    continue
                changed = capturer.has_significant_change(img, threshold)
                if not changed and not failures:
                    stop_event.wait(interval)
                    continue

                if provider is not None:
                    small = capturer.resize_for_api(img, max_size)
                    base64_image = capturer.image_to_base64(small, format="JPEG")
                    if stop_event.is_set():
                        break
                    if self._capture_paused():
                        continue
                    summary = generate_summary(base64_image, provider)
                    if not isinstance(summary, str) or not summary.strip():
                        raise RuntimeError("Empty vision response")
                    confidence, source = 0.8, "vision"
                else:
                    # OCR 认小字,分辨率别压得像按像素计费的 API 那么狠
                    small = capturer.resize_for_api(img, max(max_size, 1600))
                    if self._capture_paused():
                        continue
                    results = ocr.extract_text(small, min_confidence=0.5)
                    summary = compose_ocr_summary(results)
                    confidence, source = 0.5, "ocr"
                    if not summary:
                        if failures:
                            failures = 0
                            self._write_status(lastError=None, errorCategory=None,
                                consecutiveFailures=0, retryDelaySeconds=0, nextRetryAt=None)
                        stop_event.wait(interval)
                        continue

                if stop_event.is_set():
                    # 停止指令在分析期间到达:丢弃本轮结果,
                    # 别和 restart 后的新线程抢写 context/status。
                    break
                if self._capture_paused() or capture_revision != self._pause_revision:
                    continue
                self._write_context(summary, confidence=confidence)
                if failures:
                    _log.info("屏幕感知分析已恢复，回到正常间隔 %.0f 秒", interval)
                failures = 0
                self._write_status(
                    lastError=None, lastSummaryAt=now_iso(), summarySource=source,
                    errorCategory=None, consecutiveFailures=0, retryDelaySeconds=0, nextRetryAt=None,
                )
            except Exception as e:  # noqa: BLE001
                if stop_event.is_set():
                    break
                failures += 1
                category, message = classify_vision_error(e)
                delay = vision_retry_delay(interval, failures, category)
                retry_at = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat().replace("+00:00", "Z")
                _log.warning("%s 连续失败 %d 次，%.0f 秒后重试；等待期间不截图或请求。", message, failures, delay)
                self._write_status(lastError=message, errorCategory=category,
                    consecutiveFailures=failures, retryDelaySeconds=delay, nextRetryAt=retry_at)

            stop_event.wait(delay)
        # 只有仍是「当前一代」的线程才有资格宣告 running=False,
        # 否则 restart 后迟到退出的旧线程会把新线程的状态改成假。
        if self._stop_event is stop_event:
            self._write_status(running=False)

    @staticmethod
    def _write_context(summary: str, confidence: float = 0.8) -> None:
        """写 .personai/vision-context.json，格式与 sidecar 独立模式一致。"""
        path = get_personai_dir() / "vision-context.json"
        data = {
            "capturedAt": datetime.now(timezone.utc)
            .isoformat()
            .replace("+00:00", "Z"),
            "summary": summary,
            "confidence": confidence,
        }
        # 原子性写入：该文件每个采集周期都重写，被 context_provider 随时读取
        atomic_write_json(path, data)
