"""Galgame 状态检测器（结合 vision 摘要和 OCR 结果）。

识别当前游戏状态：对话/选项/CG/菜单/卡死。

坐标约定：传入的 ocr_results 的 bbox 必须是**相对窗口左上角**的像素坐标
（screen_capture.capture_window 的输出天然满足），frame_width/frame_height 是
该窗口的像素尺寸。所有位置判断都按尺寸比例算，不写死分辨率——galgame 窗口从
800x600 到 4K 都有，写死像素阈值换个窗口就全废。

返回的 ClickTarget 一律是可直接使用的窗口内像素坐标。
"""
from __future__ import annotations

from typing import Optional

from personai.common.log import get_logger
from personai.perception.ocr_service import OCRResult

from .types import ClickTarget, GameState

_log = get_logger("automation.galgame_detector")


def scale_ocr_to_window(
    ocr_results: list[OCRResult],
    *,
    image_size: tuple[int, int],
    window_size: tuple[int, int],
) -> list[OCRResult]:
    """把 OCR bbox 从截图像素空间换算到窗口逻辑尺寸空间。

    Windows 高 DPI 下 mss 截到的可能是物理像素（如 2560x1440），而
    GetWindowRect 返回的是逻辑像素（如 2048x1152）。点击必须用逻辑坐标，
    否则会点到窗口外。比例≈1 时原样返回，避免无谓拷贝。
    """
    img_w, img_h = image_size
    win_w, win_h = window_size
    if img_w <= 0 or img_h <= 0 or win_w <= 0 or win_h <= 0:
        return list(ocr_results)
    sx = win_w / img_w
    sy = win_h / img_h
    if abs(sx - 1.0) < 0.01 and abs(sy - 1.0) < 0.01:
        return list(ocr_results)
    out: list[OCRResult] = []
    for r in ocr_results:
        x, y, w, h = r.bbox
        out.append(
            OCRResult(
                text=r.text,
                confidence=r.confidence,
                bbox=(int(x * sx), int(y * sy), int(w * sx), int(h * sy)),
            )
        )
    return out


def clamp_target(
    target: ClickTarget, *, window_width: int, window_height: int
) -> ClickTarget:
    """把点击点钳进窗口客户矩形，避免 DPI/识别误差点到窗外。"""
    if window_width <= 1 or window_height <= 1:
        return target
    x = max(0, min(int(target.x), window_width - 1))
    y = max(0, min(int(target.y), window_height - 1))
    if x == target.x and y == target.y:
        return target
    return ClickTarget(x=x, y=y, description=target.description)


def scale_targets_to_window(
    metadata: dict,
    *,
    image_size: tuple[int, int],
    window_size: tuple[int, int],
) -> dict:
    """把判定结果里的点击点从截图像素空间换算到窗口逻辑坐标，并钳进窗内。

    判定应在截图坐标系完成（OCR bbox 同源）；真正 PostMessage 前再调用本函数。
    """
    img_w, img_h = image_size
    win_w, win_h = window_size
    if img_w <= 0 or img_h <= 0 or win_w <= 0 or win_h <= 0:
        return dict(metadata or {})
    sx = win_w / img_w
    sy = win_h / img_h

    def _map_target(t: ClickTarget) -> ClickTarget:
        mapped = ClickTarget(
            x=int(t.x * sx),
            y=int(t.y * sy),
            description=t.description,
        )
        return clamp_target(mapped, window_width=win_w, window_height=win_h)

    out = dict(metadata or {})
    btn = out.get("continue_button")
    if isinstance(btn, ClickTarget):
        out["continue_button"] = _map_target(btn)
    choices = out.get("choices")
    if isinstance(choices, list):
        fixed = []
        for item in choices:
            if (
                isinstance(item, tuple)
                and len(item) == 2
                and isinstance(item[1], ClickTarget)
            ):
                fixed.append((item[0], _map_target(item[1])))
            else:
                fixed.append(item)
        out["choices"] = fixed
    return out

# ── 布局比例常量（按窗口高度归一化）──
# galgame 通用规律：对话框贴底部，选项浮在中部偏下。
DIALOGUE_TOP_RATIO = 0.55      # 对话框文字通常在下 45% 区域
DIALOGUE_CLICK_Y_RATIO = 0.85  # 点「继续」落在对话框内部靠下
CHOICE_TOP_RATIO = 0.25        # 选项区上界
CHOICE_BOTTOM_RATIO = 0.88     # 选项区下界
CHOICE_MIN_COUNT = 2           # 至少 2 条才算选项界面
CHOICE_MAX_COUNT = 6           # 超过 6 条更像正文段落而非选项
CHOICE_TEXT_MIN = 2            # 选项文字最短（「はい」这类）
CHOICE_TEXT_MAX = 40           # 选项文字最长
# 判定为对话正文的最短长度。6 而不是 8：实机《次元错位恋人》大量短台词是
# 「……是吗？」这类 7 字带引号停顿/疑问句，8 字门槛会把它们判成 unknown，
# 自动游玩直接卡死推不动。也不能降到 5——UI 装饰字 VOICE 正好 5 字符且落在
# 对话带内，会误触发。
DIALOGUE_TEXT_MIN = 6
# 「这条文本长到绝不可能是选项标签」的门槛，与 DIALOGUE_TEXT_MIN 刻意分开：
# - DIALOGUE_TEXT_MIN 回答「多长算台词」，可以放宽（漏判＝卡住不动，代价小）
# - 这个回答「多长就绝不是选项」，必须保守（误杀＝选项少一条，会点错分支）
# 实机选项常见 6 字（「先去天台看看」），故取 10：既能挡住底部长台词混入候选，
# 又不会吃掉正常长度的选项。
CHOICE_EXCLUDE_TEXT_MIN = 10
# 名牌特征：底部短词（角色名），比正文短，但出现在极靠下的位置。
# 实测《次元错位恋人》这类画面：台词可能尚未打出 / OCR 读不到艺术字，
# 但底部名牌「索菲亚」+ REC/VOICE 能稳定识别 → 仍应判对话，点继续推进。
NAMEPLATE_TOP_RATIO = 0.88
NAMEPLATE_TEXT_MAX = 12
# 选项间距均匀度：标准差 / 平均间距 超过此值视为不规则排版（不是选项列表）
CHOICE_GAP_CV_MAX = 0.45
# 选项框宽度上限（占画面宽度比例）。对话正文会横贯大半个画面，而选项通常是
# 居中的短条；不设这道限制，底部台词会混进候选并把间距均匀度判断带偏。
CHOICE_MAX_WIDTH_RATIO = 0.6

_DIALOGUE_KEYWORDS = ("对话", "文字框", "对白", "台词", "说话", "dialogue", "text box", "textbox")
# 否定语境：vision 摘要常写「全屏插画，没有文字框」，而「没有文字框」里就含
# 「文字框」。纯子串匹配会把这种描述判成对话，正好判反，故先剔除否定片段。
_NEGATION_PREFIXES = ("没有", "无", "不是", "未见", "看不到", "no ", "without ")
_CG_KEYWORDS = ("cg", "插画", "立绘", "全屏图", "过场", "动画", "片头", "片尾")
# 菜单关键词要「整词/强特征」，避免：
# - config 命中 Claude Code 的 "claude config"
# - system 命中 UI 角落的 SYSTEM 图标字
# 标题菜单常见整词：CONTINUE / GAMESTART / DATALOAD / 存档 / 读档
_MENU_KEYWORDS = (
    "存档", "读档", "读档", "设置", "选项菜单", "返回标题", "标题画面",
    "セーブ", "ロード", "設定", "タイトル",
    "gamestart", "game start", "gameend", "game end",
    "dataload", "data load", "continue", "extramode", "extra mode",
    "quick save", "quick load", "title screen", "load game", "save game",
)
# 对话 UI 装饰字：单独出现不算菜单，也不当选项
_DIALOGUE_UI_NOISE = frozenset(
    {"rec", "voice", "auto", "skip", "log", "hide", "menu", "config", "q.save", "q.load"}
)


def _mentions(summary: str, keywords: tuple[str, ...]) -> bool:
    """摘要里是否**肯定地**提到了某类关键词。

    命中关键词后回看它前面一小段，若紧跟在否定词之后就不算命中。窗口取 4 个字，
    足以覆盖「没有/看不到」这类前缀，又不会误伤「文字框没有关闭」这种正向描述。
    """
    text = (summary or "").lower()
    for kw in keywords:
        start = 0
        while True:
            idx = text.find(kw, start)
            if idx < 0:
                break
            prefix = text[max(0, idx - 4) : idx]
            if not any(neg in prefix for neg in _NEGATION_PREFIXES):
                return True
            start = idx + len(kw)
    return False


def _in_band(y: int, height: int, top_ratio: float, bottom_ratio: float = 1.0) -> bool:
    """y 是否落在窗口高度的 [top_ratio, bottom_ratio] 区间内。"""
    if height <= 0:
        return False
    pos = y / height
    return top_ratio <= pos <= bottom_ratio


def _has_nameplate(ocr_results: list[OCRResult], frame_height: int) -> bool:
    """底部极靠下是否有角色名牌（短中文/日文词，排除 REC/VOICE 装饰）。"""
    for r in ocr_results:
        text = (r.text or "").strip()
        if not text:
            continue
        if text.lower() in _DIALOGUE_UI_NOISE:
            continue
        if len(text) > NAMEPLATE_TEXT_MAX:
            continue
        # 至少含一个 CJK 字符，避免把纯英文 UI 装饰当名牌
        if not any("一" <= ch <= "鿿" or "぀" <= ch <= "ヿ" for ch in text):
            continue
        if _in_band(r.bbox[1], frame_height, NAMEPLATE_TOP_RATIO):
            return True
    return False


def detect_dialogue_box(
    vision_summary: str,
    ocr_results: list[OCRResult],
    *,
    frame_width: int,
    frame_height: int,
) -> Optional[ClickTarget]:
    """检测对话框并返回「继续」点击位置（窗口内像素坐标）。

    三路证据任一命中即可：
    - vision 摘要提到对话框/台词
    - OCR 在窗口下部发现较长文本（对话正文）
    - OCR 在最底部发现角色名牌（台词未出/艺术字读不到时的兜底）
    """
    has_dialogue = _mentions(vision_summary, _DIALOGUE_KEYWORDS)

    has_long_text_bottom = any(
        len(r.text) >= DIALOGUE_TEXT_MIN
        and _in_band(r.bbox[1], frame_height, DIALOGUE_TOP_RATIO)
        for r in ocr_results
    )

    has_nameplate = _has_nameplate(ocr_results, frame_height)

    if not (has_dialogue or has_long_text_bottom or has_nameplate):
        return None

    return ClickTarget(
        x=frame_width // 2,
        y=int(frame_height * DIALOGUE_CLICK_Y_RATIO),
        description="对话框继续（底部中心）",
    )


def detect_choices(
    ocr_results: list[OCRResult],
    *,
    frame_width: int,
    frame_height: int,
) -> list[tuple[str, ClickTarget]]:
    """检测选项列表，返回 [(选项文本, 点击目标), ...]，按屏幕从上到下排序。

    识别依据：中部若干条短文本、纵向排列、间距大致均匀。间距不均匀的更像正文
    换行，直接判否——宁可漏判让上层回退，也不要点错。
    """
    max_width = frame_width * CHOICE_MAX_WIDTH_RATIO if frame_width > 0 else None
    candidates = [
        r
        for r in ocr_results
        if CHOICE_TEXT_MIN <= len(r.text) <= CHOICE_TEXT_MAX
        and (r.text or "").strip().lower() not in _DIALOGUE_UI_NOISE
        and _in_band(r.bbox[1], frame_height, CHOICE_TOP_RATIO, CHOICE_BOTTOM_RATIO)
        and (max_width is None or r.bbox[2] <= max_width)
        # 极底部是名牌/状态栏区域，不当选项
        and not _in_band(r.bbox[1], frame_height, NAMEPLATE_TOP_RATIO)
        # 长文本落在对话带 → 是台词正文，不是选项标签。
        # 名牌 + 正下方一句长台词会被间距均匀度放过（只有 2 条候选时不查间距），
        # 从而把对话误判成选项、点到台词上。真选项是短语，不会又是 8 字以上
        # 又在下半屏流式铺开。
        and not (
            len(r.text) >= CHOICE_EXCLUDE_TEXT_MIN
            and _in_band(r.bbox[1], frame_height, DIALOGUE_TOP_RATIO)
        )
    ]

    if not (CHOICE_MIN_COUNT <= len(candidates) <= CHOICE_MAX_COUNT):
        return []

    candidates.sort(key=lambda r: r.bbox[1])

    # 间距均匀度检查（≥3 条才有间距可比；2 条无从判断，直接放过）
    if len(candidates) >= 3:
        ys = [r.bbox[1] for r in candidates]
        gaps = [ys[i + 1] - ys[i] for i in range(len(ys) - 1)]
        avg_gap = sum(gaps) / len(gaps)
        if avg_gap <= 0:
            return []
        variance = sum((g - avg_gap) ** 2 for g in gaps) / len(gaps)
        cv = (variance ** 0.5) / avg_gap  # 变异系数，与分辨率无关
        if cv > CHOICE_GAP_CV_MAX:
            return []

    choices: list[tuple[str, ClickTarget]] = []
    for r in candidates:
        x, y, width, height = r.bbox
        choices.append(
            (
                r.text,
                ClickTarget(
                    x=x + width // 2,
                    y=y + height // 2,
                    description=f"选项: {r.text}",
                ),
            )
        )
    return choices


def _is_menu_text(text: str) -> bool:
    """OCR 文本是否像标题/系统菜单项。"""
    raw = (text or "").strip().lower()
    if not raw:
        return False
    compact = raw.replace(" ", "").replace("　", "")
    for kw in _MENU_KEYWORDS:
        if " " in kw:
            if kw in raw:
                return True
        elif kw in compact or kw in raw:
            return True
    return False


def detect_game_state(
    vision_summary: str,
    ocr_results: Optional[list[OCRResult]] = None,
    *,
    frame_width: int,
    frame_height: int,
) -> tuple[GameState, dict]:
    """综合检测游戏状态。

    判定顺序即优先级：菜单 > 选项 > 对话 > CG > unknown。

    菜单排在选项前，是因为「存档 / 读档 / 设置」这类菜单项本身就是一组短文本、
    纵向等距排列，完全符合选项列表的形状特征——若先判选项，存档界面会被当成
    剧情分支，点下去就是乱存档。选项再排在对话前：选项界面通常同时留着对话框，
    误判成 dialogue 会导致盲点「继续」，把选择权交给随机点击。

    Returns:
        (状态, metadata)；metadata 可能含 choices / continue_button。
    """
    metadata: dict = {}
    results = ocr_results or []
    summary = (vision_summary or "").lower()

    if any(_is_menu_text(r.text) for r in results):
        return "menu", metadata

    choices = detect_choices(
        results, frame_width=frame_width, frame_height=frame_height
    )
    if choices:
        metadata["choices"] = choices
        return "choice", metadata

    dialogue_btn = detect_dialogue_box(
        vision_summary, results, frame_width=frame_width, frame_height=frame_height
    )
    if dialogue_btn:
        metadata["continue_button"] = dialogue_btn
        return "dialogue", metadata

    if _mentions(summary, _CG_KEYWORDS):
        return "cg", metadata

    return "unknown", metadata


def detect_stuck(state_history: list[GameState], window_size: int = 10) -> bool:
    """连续 window_size 次同一非交互状态 → 疑似卡死。

    dialogue / choice 不算卡死：对话可能连点多次仍是对话，选项会一直停在那里
    等人决定。unknown / cg / menu 连续不变才是真的推不动。
    """
    if window_size <= 0 or len(state_history) < window_size:
        return False

    recent = state_history[-window_size:]
    if len(set(recent)) != 1:
        return False
    return recent[0] not in ("dialogue", "choice")
