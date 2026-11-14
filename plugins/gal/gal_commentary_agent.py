"""桌宠对本机游戏「看画面→吐槽/选分支」的 LLM 反馈层。

为什么存在：
  `GalgamePlayer` 只负责「截图→OCR→判定→点击推进」，它本身不接 LLM——
  选项决策原本留给外部注入的 `choose_fn`。本模块把桌宠的 LLM（vision 模型）
  接到那个缺口上：让桌宠看游戏当前帧，在**合适的时机**选分支、偶尔吐槽一句。

时机（事件驱动，不是每帧调 LLM）：
  - 直觉：不是每句台词都值得吐槽，也不是每帧都要问一句。
  - 只在三类「有反应价值」的节点才调一次桌宠：
      1. **选项界面（choice）**——必须决策，顺带吐槽，零额外成本
      2. **CG / 名场面**——有画面，值得一句（限流：每 N 个 CG 才问一次）
      3. **周期性暖场**——每 N 轮正文来一句，避免全静默
    普通对话正文完全静默推进，不调 LLM——省 API、不打扰、不喧宾夺主。

决策返回结构（JSON，强制结构化输出）：
  { "choice": <int|null>, "comment": <str|""> }
  - choice：选项界面时返回选中下标（0-based）；非选项界面传 null
  - comment：想吐槽/旁白的文本；不想说就空字符串

复用栈：
  - ModelService.complete_chat_result —— 发给桌宠配置的模型
  - screen_capture.capture_window —— 当前帧截图（base64）
  - ocr 全文 —— 与截图一起给桌宠（让它看清文字）
  不复制截图循环：GalgamePlayer._observe 已经截了，这里用同一帧。

时间代价提示：每次联系桌宠 = 1 次 vision HTTP 调用（几十秒量级），
所以节流不是可选项而是必须项。

本模块保持无 GUI 依赖：产出的 comment 交给上层去气泡显示，
本模块不碰 Qt / 桌宠窗口。
"""
from __future__ import annotations

import base64
import io
import json
import logging
import re
from dataclasses import dataclass
from typing import Optional

from personai.common.log import get_logger
from personai.perception.ocr_service import OCRResult

from .types import ClickTarget

_log = get_logger("automation.gal_commentary_agent")

# JSON 响应里含 ```fences``` 时剥掉，取 code block 内容
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.S)


@dataclass(frozen=True)
class GalCommentaryConfig:
    """吐槽/选分支的触发与限流参数。"""

    enabled: bool = False           # 默认关：桌宠不介入，纯本地静默推进
    provider_mode: str = "default"  # 模型配置的 mode
    # 每 N 个「正文-选项」周期后，允许在对话中穿插一句暖场吐槽
    warmup_interval: int = 20
    # 每多少个 CG 才问一次（CG 画面多但值得吐槽的少）
    cg_interval: int = 5
    max_tokens: int = 300
    timeout: float = 45.0


@dataclass
class GalCommentaryDecision:
    """桌宠对当前帧的反馈。"""

    choice: Optional[int] = None    # 0-based；非选项界面为 None
    comment: str = ""               # 吐槽文本；空字符串 = 不说话


class GalCommentaryAgent:
    """把桌宠 LLM 接到得记。构造不产生副作用，`maybe_decide()` 才真正调 LLM。"""

    def __init__(
        self,
        *,
        config: Optional[GalCommentaryConfig] = None,
        model_override=None,
    ) -> None:
        self._config = config or GalCommentaryConfig()
        self._model = model_override  # 测试可注入假模型
        self._cg_count = 0
        self._dialog_since_decide = 0
        self._warned_no_vision = False  # 「没配视觉模型」只告警一次,不刷日志

    @property
    def enabled(self) -> bool:
        return bool(getattr(self._config, "enabled", False))

    # ── 触发判定（事件驱动 → 是否值得调一次 LLM）──

    def should_consult(self, state: str, *, choices_exist: bool) -> tuple[bool, str]:
        """当前帧是否值得打扰桌宠。返回 (是否, 原因)。

        原则：
        - choice：必须让桌宠选分支 → 调
        - cg：画面值得吐槽，但限流（每 N 个才问一次）
        - dialogue 正文：不调（除非到了暖场间隔）
        - 其它（unknown/menu/待机）：不调
        """
        if not self.enabled:
            return False, "桌宠吐槽未开启"
        if state == "choice" and choices_exist:
            return True, "剧情选项，需要桌宠选分支"
        if state == "cg":
            self._cg_count += 1
            if self._cg_count % max(1, self._config.cg_interval) == 0:
                return True, "CG 名场面，值得一句"
            return False, "CG 限流，本轮不打扰"
        if state == "dialogue":
            self._dialog_since_decide += 1
            if self._dialog_since_decide >= max(1, self._config.warmup_interval):
                self._dialog_since_decide = 0
                return True, "正文走了一段，暖场一句"
            return False, "普通对话静默推进"
        return False, f"状态 {state!r} 不触发桌宠"

    # ── 真正调 LLM ──

    def maybe_decide(
        self,
        *,
        state: str,
        ocr_results: list[OCRResult],
        frame_jpeg_bytes: Optional[bytes],
        choices: list[tuple[str, ClickTarget]] | None = None,
    ) -> Optional[GalCommentaryDecision]:
        """根据当前帧生成桌宠反馈；不需要打扰时返回 None。

        Args:
            state: detect_game_state 的判定
            ocr_results: 当前帧 OCR 全文
            frame_jpeg_bytes: 当前帧 JPEG 字节（base64 用）；None 则只给文字
            choices: 选项列表 [(文本, 目标)]，仅 choice 时非空

        Returns:
            桌宠想说什么/选什么；本轮不该打扰时 None。
        """
        should, _ = self.should_consult(
            state, choices_exist=bool(choices)
        )
        if not should:
            return None

        prompt = self._build_prompt(state, ocr_results, choices)
        try:
            raw = self._ask_model(prompt, frame_jpeg_bytes)
            return self._parse(raw, state, choices)
        except Exception as exc:  # noqa: BLE001
            _log.warning("桌宠反馈失败（本轮跳过）: %s", exc)
            return GalCommentaryDecision(choice=None, comment="")

    # ── prompt / 调用 ──

    def _build_prompt(
        self,
        state: str,
        ocr_results: list[OCRResult],
        choices: list[tuple[str, ClickTarget]] | None,
    ) -> str:
        lines = [
            "你是一个正在陪主人玩 galgame 的桌宠，正看着当前这一帧游戏画面。",
            "请基于画面和文字给出反应。",
        ]
        lines.append(f"\n当前状态：{state}")
        if choices:
            lines.append("画面里有选项，请选一个（返回下标并解释为什么）：")
            for i, (text, _t) in enumerate(choices):
                lines.append(f"  [{i}] {text}")
        text_blocks = " | ".join(
            r.text for r in (ocr_results or []) if r.text
        )
        if text_blocks:
            lines.append(f"\n画面文字（OCR）：{text_blocks}")
        lines.append(
            '\n\n只返回一个 JSON 对象：'
            '{"choice": <下标 or null>, "comment": "<一句吐槽，不想说就空字符串>"}'
        )
        return "\n".join(lines)

    def _ask_model(self, prompt: str, frame_jpeg_bytes: Optional[bytes]) -> str:
        """调模型服务 发一条带/不带图的消息，返回模型文本。"""
        if self._model is not None:
            # 测试注入：假模型（可呼叫则调用，否则当作固定文本）
            if callable(self._model):
                return str(self._model(prompt))
            return str(self._model)
        from personai.providers.model_config import resolve_vision_model_config
        from personai.services.model_access import get_model_service

        # 带图必须走视觉模型:主对话模型多半不支持 image_url,混发直接 400。
        # 没配视觉模型就把图丢掉,退化成纯 OCR 文本判断——能干活,只是看不见画面。
        vision_cfg = None
        if frame_jpeg_bytes:
            vision_cfg = resolve_vision_model_config()
            if vision_cfg is None:
                if not self._warned_no_vision:
                    self._warned_no_vision = True
                    _log.warning(
                        "未配置视觉模型(visionProviderId / 屏幕感知模型),"
                        "吐槽降级为纯文本判断。在设置里选一个支持图片的模型即可恢复看图。"
                    )
                frame_jpeg_bytes = None

        # 多模态消息：带图时用 OpenAI content parts 结构（image_url），
        # complete_chat_result 直接把 messages 透传给端点，天然支持。
        if frame_jpeg_bytes:
            b64 = base64.b64encode(frame_jpeg_bytes).decode("ascii")
            content: list = [
                {"type": "text", "text": prompt},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
                },
            ]
            messages = [{"role": "user", "content": content}]
        else:
            messages = [{"role": "user", "content": prompt}]

        from personai.metrics.usage import usage_source

        with usage_source("automation"):
            result = get_model_service().complete_chat_result(
                messages,
                mode=self._config.provider_mode,
                config=vision_cfg,
                max_tokens=self._config.max_tokens,
                timeout=self._config.timeout,
            )
        return (result.content or "").strip()

    def _parse(
        self,
        raw: str,
        state: str,
        choices: list[tuple[str, ClickTarget]] | None,
    ) -> GalCommentaryDecision:
        """解析模型文本 → 结构化决策。尽量容忍杂讯。"""
        raw = raw.strip()
        m = _FENCE_RE.search(raw)
        if m:
            raw = m.group(1).strip()
        try:
            data = json.loads(raw)
        except Exception:
            # 模型没按 JSON 回：尝试从文本里抠 choice
            return self._fallback(raw, state, choices)

        choice = data.get("choice") if isinstance(data, dict) else None
        if isinstance(choice, bool) or choice is None:
            choice = None
        else:
            try:
                choice = int(choice)
            except (TypeError, ValueError):
                choice = None
        # 只有选项界面才允许有 choice；且必须在下标范围内
        if state == "choice" and choices is not None:
            if choice is None or not (0 <= choice < len(choices)):
                choice = 0  # 下标越界则回退第一个
        else:
            choice = None  # 非选项界面不允许选

        comment = data.get("comment") if isinstance(data, dict) else None
        comment = str(comment or "").strip()
        if not comment:
            # 状态机：普通选项时说完选哪个即可，不给狗尾续貂的空话
            pass
        return GalCommentaryDecision(choice=choice, comment=comment)

    def _fallback(
        self,
        raw: str,
        state: str,
        choices: list[tuple[str, ClickTarget]] | None,
    ) -> GalCommentaryDecision:
        """模型没给 JSON：从纯文本里找「[下标]」或最后一行做软回退。"""
        if state == "choice" and choices:
            # 找形如 [0] / （1） 的下标
            nums = re.findall(r"[\[（(]\s*(\d+)\s*[）)\]]", raw)
            if nums:
                idx = int(nums[0])
                if 0 <= idx < len(choices):
                    return GalCommentaryDecision(choice=idx, comment=raw[:120])
            # 否则默认第一个
            return GalCommentaryDecision(choice=0, comment=raw[:120])
        return GalCommentaryDecision(choice=None, comment=raw[:120])
