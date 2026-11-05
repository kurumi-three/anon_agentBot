"""Builtin read-only tools for PersonAI agents."""
from __future__ import annotations
from personai.tools.capabilities import ToolCapabilities, path_read, study_read, study_import

import json
import re
from pathlib import Path
from typing import Any, Optional

from personai.perception import context_provider
from personai.memory import decision_cards
from personai.prompts import knowledge_loader
from personai.common.log import get_logger
from .policy import (
    PathSandboxError,
    ToolsConfig,
    load_tools_config,
    match_workspace_path,
    resolve_in_workspace,
    sandbox_error_text,
)
from .registry import ToolRegistry
from .types import ToolResult, ToolSpec

_log = get_logger("tools.builtin")

_SKIP_DIR_NAMES = {
    ".git",
    "node_modules",
    "venv",
    ".venv",
    "__pycache__",
    "dist",
    ".personai",
    "cdp-shots",
    "cdp-art-shots",
}

_SEARCH_PER_FILE_DEFAULT = 3
_STUDY_DIR_NAME = "study"


def _cfg(config: Optional[ToolsConfig] = None) -> ToolsConfig:
    from .file_sandbox import apply
    return apply(config if config is not None else load_tools_config())


def _ok(text: str) -> ToolResult:
    return ToolResult(ok=True, content=text)


def _err(text: str) -> ToolResult:
    return ToolResult(ok=False, content="", error=text)


def tool_get_screen_summary(_args: dict[str, Any]) -> ToolResult:
    try:
        vis = context_provider.read_vision_context()
    except Exception as exc:  # noqa: BLE001
        return _err(f"read vision context failed: {exc}")
    if not vis:
        return _ok(
            "暂无新鲜屏幕摘要。可能原因：屏幕感知未开启、vision 模型调用失败、"
            "或摘要已超过新鲜度窗口（默认 5 分钟）。"
        )
    summary = str(vis.get("summary") or "").strip()
    age = vis.get("_ageSeconds")
    age_txt = ""
    try:
        age_txt = f"（约 {max(0, int(float(age)))} 秒前）"
    except (TypeError, ValueError):
        pass
    if not summary:
        return _ok(f"屏幕摘要为空{age_txt}。")
    return _ok(f"当前屏幕概况{age_txt}：{summary}")


def tool_get_code_context(_args: dict[str, Any]) -> ToolResult:
    try:
        ctx = context_provider.read_code_context()
    except Exception as exc:  # noqa: BLE001
        return _err(f"read code context failed: {exc}")
    if not ctx:
        return _ok(
            "暂无新鲜代码上下文。可能原因：代码监听未开启，或最近改动已超过新鲜度窗口。"
        )
    text = context_provider.format_code_context_for_prompt(ctx)
    return _ok(text or "代码上下文存在但无可渲染的改动列表。")


def tool_list_files(args: dict[str, Any], *, config: Optional[ToolsConfig] = None) -> ToolResult:
    cfg = _cfg(config)
    path = str(args.get("path") or ".").strip() or "."
    glob_pat = str(args.get("glob") or "*").strip() or "*"
    try:
        root = resolve_in_workspace(path, cfg, must_exist=True)
    except PathSandboxError as exc:
        return _err(sandbox_error_text(exc))
    if not root.is_dir():
        return _err(f"not a directory: {path}")

    entries: list[str] = []
    try:
        # Non-recursive by default; support ** for recursive.
        if "**" in glob_pat:
            pattern = glob_pat
            # pathlib rglob wants pattern relative to root without **/
            leaf = glob_pat.split("**/")[-1] or "*"
            iterator = root.rglob(leaf)
        else:
            iterator = root.glob(glob_pat)
        for item in sorted(iterator, key=lambda p: p.as_posix()):
            # skip heavy trees
            parts = set(item.parts)
            if parts & _SKIP_DIR_NAMES:
                continue
            # 主工作区内外统一走同一套判定；额外目录里的条目用绝对路径回报，
            # 这样模型下一步 read_file 原样传回也能命中（相对路径只对主工作区成立）。
            matched = match_workspace_path(item, cfg)
            if matched is None:
                continue
            matched_root, rel, resolved_item = matched
            display = rel if matched_root == cfg.workspace_root.resolve() else resolved_item.as_posix()
            kind = "dir" if item.is_dir() else "file"
            entries.append(f"{kind}\t{display}")
            if len(entries) >= cfg.max_list_entries:
                entries.append(f"… truncated at {cfg.max_list_entries}")
                break
    except OSError as exc:
        return _err(f"list failed: {exc}")

    if not entries:
        return _ok(f"(empty) path={path} glob={glob_pat}")
    return _ok("\n".join(entries))


def tool_read_file(args: dict[str, Any], *, config: Optional[ToolsConfig] = None) -> ToolResult:
    cfg = _cfg(config)
    path = str(args.get("path") or "").strip()
    if not path:
        return _err("path is required")
    start_line = int(args.get("start_line") or 1)
    max_lines = int(args.get("max_lines") or 200)
    start_line = max(1, start_line)
    max_lines = max(1, min(max_lines, 400))

    try:
        file_path = resolve_in_workspace(path, cfg, must_exist=True)
    except PathSandboxError as exc:
        return _err(sandbox_error_text(exc))
    if not file_path.is_file():
        return _err(f"not a file: {path}")

    try:
        size = file_path.stat().st_size
    except OSError as exc:
        return _err(f"stat failed: {exc}")
    if size > cfg.max_file_bytes:
        return _err(
            f"file too large ({size} bytes > maxFileBytes {cfg.max_file_bytes}); "
            "read a smaller file or raise the limit carefully"
        )

    try:
        # utf-8 with replacement — tools are for code/text, not binaries
        text = file_path.read_text("utf-8", errors="replace")
    except OSError as exc:
        return _err(f"read failed: {exc}")

    # Mask before slicing so partial reads cannot expose multiline credentials.
    from personai.agent.tool_evidence import redact_text
    text = redact_text(text, limit=None, preserve_lines=True)
    lines = text.splitlines()
    end = min(len(lines), start_line - 1 + max_lines)
    chunk = lines[start_line - 1 : end]
    numbered = [f"{start_line + i:>5}|{line}" for i, line in enumerate(chunk)]
    header = (
        f"file={path} lines={start_line}-{end} of {len(lines)} "
        f"bytes={size}"
    )
    body = "\n".join(numbered) if numbered else "(empty range)"
    return _ok(header + "\n" + body)


def tool_search_workspace(
    args: dict[str, Any],
    *,
    config: Optional[ToolsConfig] = None,
) -> ToolResult:
    cfg = _cfg(config)
    query = str(args.get("query") or "").strip()
    if not query:
        return _err("query is required")
    path = str(args.get("path") or ".").strip() or "."
    max_hits = int(args.get("max_hits") or cfg.max_search_hits)
    max_hits = max(1, min(max_hits, cfg.max_search_hits))

    try:
        root = resolve_in_workspace(path, cfg, must_exist=True)
    except PathSandboxError as exc:
        return _err(sandbox_error_text(exc))
    if root.is_file():
        roots = [root]
    else:
        roots = []
        try:
            for item in root.rglob("*"):
                if not item.is_file():
                    continue
                if set(item.parts) & _SKIP_DIR_NAMES:
                    continue
                if item.suffix.lower() in {
                    ".png",
                    ".jpg",
                    ".jpeg",
                    ".gif",
                    ".webp",
                    ".ico",
                    ".pdf",
                    ".zip",
                    ".exe",
                    ".dll",
                    ".pyd",
                    ".so",
                    ".dylib",
                    ".bin",
                    ".vrm",
                    ".obj",
                    ".mtl",
                    ".fbx",
                    ".wasm",
                }:
                    continue
                roots.append(item)
        except OSError as exc:
            return _err(f"walk failed: {exc}")

    # 多词查询:空格分隔,每个词独立匹配(大小写不敏感)。原先只认整句子串,
    # 「洛必达 条件」这种两个词就查不到。
    terms = [t for t in query.lower().split() if t]
    if not terms:
        return _err("query is required")
    per_file = int(args.get("per_file") or _SEARCH_PER_FILE_DEFAULT)
    per_file = max(1, min(per_file, max_hits))

    # 每个文件:命中的词数、命中行(按行内命中词数排序)。文件按「命中词数多 →
    # 命中行多」排序,再各取前 per_file 行。这样高频词不会被字母序第一个
    # 文件霸占全部名额,多词查询里同时命中所有词的文件也会排前面。
    ranked: list[tuple[int, int, str, list[tuple[int, int, str]]]] = []
    primary_root = cfg.workspace_root.resolve()
    for file_path in roots:
        matched = match_workspace_path(file_path, cfg)
        if matched is None:
            continue
        matched_root, rel, resolved_file = matched
        # 额外目录用绝对路径回报，保证返回的路径能原样交给 read_file。
        display = rel if matched_root == primary_root else resolved_file.as_posix()
        try:
            if file_path.stat().st_size > cfg.max_file_bytes:
                continue
            text = file_path.read_text("utf-8", errors="replace")
        except OSError:
            continue
        from personai.agent.tool_evidence import redact_text
        text = redact_text(text, limit=None, preserve_lines=True)
        matched_terms: set[str] = set()
        lines: list[tuple[int, int, str]] = []  # (-命中词数, 行号, 片段)
        for i, line in enumerate(text.splitlines(), start=1):
            lowered = line.lower()
            hit_terms = [t for t in terms if t in lowered]
            if not hit_terms:
                continue
            matched_terms.update(hit_terms)
            snippet = line.strip()
            if len(snippet) > 200:
                snippet = snippet[:200] + "…"
            lines.append((-len(hit_terms), i, snippet))
        if not lines:
            continue
        lines.sort()
        ranked.append((-len(matched_terms), -len(lines), display, lines[:per_file]))
    ranked.sort()

    hits: list[str] = []
    total_files = len(ranked)
    for _neg_terms, _neg_lines, rel, lines in ranked:
        for _neg, i, snippet in sorted(lines, key=lambda p: p[1]):
            hits.append(f"{rel}:{i}: {snippet}")
            if len(hits) >= max_hits:
                break
        if len(hits) >= max_hits:
            break
    if not hits:
        return _ok(f"no matches for {query!r} under {path}")
    header = f"{total_files} 个文件命中，按相关度排序，每文件最多 {per_file} 行："
    return _ok(header + "\n" + "\n".join(hits))


def tool_search_study(
    args: dict[str, Any],
    *,
    config: Optional[ToolsConfig] = None,
) -> ToolResult:
    """在 study/ 学习资料里做排序检索(BM25),返回带来源与行号的片段。"""
    from personai.learning import study_index

    cfg = _cfg(config)
    query = str(args.get("query") or "").strip()
    if not query:
        return _err("query is required")
    subject = str(args.get("subject") or "").strip()
    limit = int(args.get("limit") or 5)
    limit = max(1, min(limit, 10))

    try:
        root = resolve_in_workspace(_STUDY_DIR_NAME, cfg, must_exist=True)
    except PathSandboxError as exc:
        return _err(
            f"study/ 不可用：{exc}。需要目录存在且 tools.allowedPaths 包含 \"study/\"。"
        )
    if not root.is_dir():
        return _err("study/ 不是目录")

    try:
        hits = study_index.search(query, root=root, subject=subject, limit=limit)
    except Exception as exc:  # noqa: BLE001
        return _err(f"检索失败：{type(exc).__name__}: {exc}")
    if not hits:
        chunks = study_index.load_chunks(root)
        if not chunks:
            return _ok(
                "study/ 里还没有任何资料。先用 tools/study_ingest.py 把 PDF/MD 转进来。"
            )
        scope = f"（科目 {subject}）" if subject else ""
        return _ok(
            f"study/{scope} 里没有与「{query}」相关的内容。"
            "换几个更具体的术语再试，或者告诉用户教材里没找到。"
        )
    body = study_index.format_hits(hits, path_prefix=f"{_STUDY_DIR_NAME}/")
    return _ok(
        f"共 {len(hits)} 条命中（按相关度）。片段不够时用 read_file 读对应路径，"
        "start_line 取冒号后的行号：\n\n" + body
    )


def tool_import_study_material(args: dict[str, Any]) -> ToolResult:
    """把用户给的 PDF/MD 文件或目录转进 study/<集合>/<科目>/。

    Agent 调用遵守会话的读取边界与写入权限，产物落在固定工作区的 study/。
    非 Agent 的本地导入保留原有显式调用约定。
    """
    from personai.learning import study_ingest

    raw_path = str(args.get("path") or "").strip().strip('"').strip("'")
    subject = str(args.get("subject") or "").strip()
    if not raw_path:
        return _err("path 不能为空：告诉我文件或文件夹在哪")
    if not subject:
        return _err("subject 不能为空：这份资料属于哪一科（数学/英语/计算机基础/英语四级…）")
    collection = str(args.get("collection") or study_ingest.DEFAULT_COLLECTION).strip()
    engine = str(args.get("engine") or study_ingest.ENGINE_AUTO).strip().lower()
    if engine not in study_ingest.ENGINES:
        engine = study_ingest.ENGINE_AUTO

    from personai.agent.tool_context import optional_current
    out_root = None
    if optional_current() is not None:
        from .file_sandbox import import_paths
        try:
            target, files, out_root = import_paths(args, _cfg())
        except (PathSandboxError, ValueError, OSError) as exc:
            return _err(f"导入未执行：{exc}")
    else:
        target = Path(raw_path).expanduser()
        files = study_ingest._collect(target)
    if not target.exists():
        return _err(f"找不到：{raw_path}")
    if not files:
        return _err(f"{raw_path} 下没有 .pdf 或 .md 文件（只支持这两种）")

    try:
        report = study_ingest.ingest_paths(
            files, subject=subject, collection=collection, engine=engine, out_root=out_root
        )
    except Exception as exc:  # noqa: BLE001
        return _err(f"导入失败：{type(exc).__name__}: {exc}")

    try:
        rel_out = report.out_dir.resolve().relative_to(study_ingest.get_app_root().resolve()).as_posix()
    except ValueError:
        rel_out = report.out_dir.as_posix()
    lines = [f"已导入到 {rel_out}/，共 {len(report.notes)} 篇笔记："]
    for name, count in report.converted:
        used = report.engines.get(name)
        tag = f"（引擎 {'MinerU' if used == study_ingest.ENGINE_MINERU else used}）" if used else ""
        lines.append(f"  + {name} → {count} 篇{tag}")
    for name, why in report.failed:
        lines.append(f"  x {name}：{why}")
    for warning in report.warnings:
        lines.append(f"  ! {warning}")
    if not report.converted:
        return _err("\n".join(lines[1:]) or "没有文件转换成功")
    lines.append("之后问相关内容我会先用 search_study 查这些资料。")
    # 收据由本地回读刚写入的笔记得到，不由模型填报；笔记不在当前工具工作区内就不登记。
    from personai.agent.artifacts import MAX_OUTPUTS, receipts_for_written_files

    receipts = receipts_for_written_files(report.notes)
    if receipts and len(report.notes) > MAX_OUTPUTS:
        lines.append(
            f"交付收据最多登记 {MAX_OUTPUTS} 篇，本次有 {len(report.notes) - MAX_OUTPUTS} 篇笔记未登记收据"
            f"（文件都已在 {rel_out}/ 下）。"
        )
    if report.used_pypdf_for_pdf:
        lines.append(
            "注意：这次 PDF 是用 pypdf 只抽文字层，公式、上下标、双栏排版可能乱码。"
            "数学类资料建议安装 MinerU（tools/setup_mineru.ps1）后重新导入。"
        )
    if report.failed:
        lines.append("失败的文件多半是扫描版（没有文字层），需要先 OCR。")
    return ToolResult(ok=True, content="\n".join(lines), artifacts=receipts)


def tool_search_knowledge(args: dict[str, Any]) -> ToolResult:
    query = str(args.get("query") or "").strip()
    if not query:
        return _err("query is required")
    limit = int(args.get("limit") or 5)
    limit = max(1, min(limit, 10))

    parts: list[str] = []

    try:
        docs = knowledge_loader.select_relevant_docs(
            knowledge_loader.load_knowledge_docs(),
            query,
            max_docs=limit,
        )
        if docs:
            parts.append("## knowledge/")
            for doc in docs:
                body = doc.content.strip()
                if len(body) > 800:
                    body = body[:800] + "…"
                parts.append(f"### {doc.title} ({doc.relative_path})\n{body}")
    except Exception as exc:  # noqa: BLE001
        parts.append(f"knowledge search error: {exc}")

    try:
        cards = decision_cards.find_relevant(query, limit=limit)
        if cards:
            parts.append("## decision cards")
            for card in cards:
                title = str(card.get("title") or card.get("topic") or card.get("id") or "")
                conclusion = str(card.get("conclusion") or "").strip()
                if len(conclusion) > 400:
                    conclusion = conclusion[:400] + "…"
                parts.append(f"- {title}: {conclusion}")
    except Exception as exc:  # noqa: BLE001
        parts.append(f"decision card search error: {exc}")

    if not parts:
        return _ok(f"no knowledge hits for {query!r}")
    return _ok("\n\n".join(parts))


# ── UI automation read-only tools ──


def _resolve_game_window(title_pattern: str):
    """按标题找窗口；没给标题就用前台窗口。返回 (window, error_text)。"""
    from ..automation import window_control

    if not window_control.available():
        return None, "UI 自动化不可用：当前平台没有 win32gui（仅 Windows 支持）。"

    pattern = str(title_pattern or "").strip()
    if pattern:
        window = window_control.find_window_by_title(pattern)
        if window is None:
            return None, f"没有找到标题匹配 {pattern!r} 的可见窗口。"
        return window, ""

    window = window_control.get_foreground_window()
    if window is None:
        return None, "无法获取前台窗口。"
    return window, ""


def tool_detect_game_state(args: dict[str, Any]) -> ToolResult:
    """截取游戏窗口 → OCR → 启发式判定状态（对话/选项/CG/菜单）。"""
    from ..automation import galgame_detector
    from ..automation.ocr_service import get_ocr_service
    from ..automation.screen_capture import CaptureExcludedError, capture_window

    window, error = _resolve_game_window(args.get("window_title", ""))
    if window is None:
        return _err(error)

    try:
        image = capture_window(window)
    except CaptureExcludedError as exc:
        return _err(str(exc))
    if image is None:
        return _err(f"截取窗口失败：{window.title!r}（{window.width}x{window.height}）")

    ocr_results = get_ocr_service().extract_text(image)
    vision_summary = ""
    try:
        vis = context_provider.read_vision_context()
        if vis:
            vision_summary = str(vis.get("summary") or "")
    except Exception:  # noqa: BLE001
        pass  # vision 只是辅助信号，拿不到就纯靠 OCR

    state, metadata = galgame_detector.detect_game_state(
        vision_summary,
        ocr_results,
        frame_width=image.width,
        frame_height=image.height,
    )
    metadata = galgame_detector.scale_targets_to_window(
        metadata,
        image_size=(image.width, image.height),
        window_size=(window.width, window.height),
    )

    lines = [
        f"窗口：{window.title!r}（{window.process}，{window.width}x{window.height}）",
        f"状态：{state}",
        f"OCR 文本块：{len(ocr_results)}",
    ]
    if not ocr_results:
        lines.append(
            "（OCR 没有识别到文字：可能 RapidOCR 未装好，或画面确实无文字）"
        )

    choices = metadata.get("choices") or []
    if choices:
        lines.append("候选选项（窗口相对坐标，可直接用于点击）：")
        for idx, (text, target) in enumerate(choices):
            lines.append(f"  [{idx}] {text}  → ({target.x}, {target.y})")

    button = metadata.get("continue_button")
    if button is not None:
        lines.append(f"继续按钮：({button.x}, {button.y}) — {button.description}")

    if vision_summary:
        lines.append(f"屏幕摘要（辅助）：{vision_summary[:200]}")

    return _ok("\n".join(lines))


def tool_ocr_extract_text(args: dict[str, Any]) -> ToolResult:
    """OCR 提取窗口（或其中一块区域）的文字，坐标以窗口左上角为原点。"""
    from ..automation.ocr_service import get_ocr_service
    from ..automation.screen_capture import CaptureExcludedError, capture_window, region_offset

    window, error = _resolve_game_window(args.get("window_title", ""))
    if window is None:
        return _err(error)

    region = args.get("region") if isinstance(args.get("region"), dict) else None
    try:
        image = capture_window(window, region=region)
    except CaptureExcludedError as exc:
        return _err(str(exc))
    if image is None:
        return _err(f"截取窗口失败：{window.title!r}")

    results = get_ocr_service().extract_text(image)
    if not results:
        return _ok(
            f"窗口 {window.title!r} 未识别到文字。"
            "（可能画面无文字，或 RapidOCR 不可用——见日志 automation.ocr_service）"
        )

    off_x, off_y = region_offset(region)
    lines = [f"窗口 {window.title!r} 识别到 {len(results)} 段文字（坐标相对窗口左上角）："]
    for item in results:
        x, y, w, h = item.bbox
        lines.append(
            f"- {item.text!r} conf={item.confidence:.2f} "
            f"bbox=({x + off_x}, {y + off_y}, {w}, {h})"
        )
    return _ok("\n".join(lines))


def tool_get_system_status(_args: dict[str, Any]) -> ToolResult:
    """本机系统状态:时间/时区/系统版本/开机时长/CPU/内存/磁盘/电量。

    psutil 是可选依赖:缺失时降级为仅时间与系统版本,不报错。
    有意不含进程列表——那会把用户开着什么软件送进 LLM 上下文,
    隐私敏感;屏幕感知已有独立开关管这类信息。
    """
    import platform
    from datetime import datetime

    now = datetime.now().astimezone()
    weekdays = "一二三四五六日"
    lines = [
        f"当前时间：{now.strftime('%Y-%m-%d %H:%M:%S')} 星期{weekdays[now.weekday()]}"
        f"（UTC{now.strftime('%z')}）",
        f"系统：{platform.system()} {platform.release()}",
    ]
    try:
        import psutil
    except ImportError:
        lines.append("（psutil 未安装：CPU/内存/电量等动态指标不可用）")
        return _ok("\n".join(lines))

    try:
        boot = datetime.fromtimestamp(psutil.boot_time()).astimezone()
        total_min = max(0, int((now - boot).total_seconds()) // 60)
        lines.append(f"开机时长：{total_min // 60} 小时 {total_min % 60} 分钟")
    except Exception:  # noqa: BLE001 — 单项失败只是少一行
        pass
    try:
        # interval=None 取上次采样以来的均值,不阻塞工具环
        lines.append(f"CPU 占用：{psutil.cpu_percent(interval=None):.0f}%")
        mem = psutil.virtual_memory()
        lines.append(
            f"内存：已用 {mem.percent:.0f}%（共 {mem.total / 1024**3:.1f} GB）"
        )
    except Exception:  # noqa: BLE001
        pass
    try:
        disk = psutil.disk_usage(str(Path.home().anchor or "/"))
        lines.append(
            f"系统盘：已用 {disk.percent:.0f}%（剩余 {disk.free / 1024**3:.1f} GB）"
        )
    except Exception:  # noqa: BLE001
        pass
    try:
        batt = psutil.sensors_battery()
        if batt is not None:
            state = "充电中" if batt.power_plugged else "使用电池"
            lines.append(f"电量：{batt.percent:.0f}%（{state}）")
    except Exception:  # noqa: BLE001
        pass
    return _ok("\n".join(lines))


_MEMORY_KIND_MAP = {
    "preference": "user_preference",
    "habit": "life_habit",
    "date": "important_date",
    "knowledge": "knowledge",
    "project": "project_context",
    "emotion": "emotion_state",
}


def tool_save_memory(args: dict[str, Any]) -> ToolResult:
    """把用户明说要记住的事写进长期记忆(跨对话持久,自动注入后续提示词)。"""
    from personai.memory import facts as memory

    kind = str(args.get("kind") or "").strip()
    key = str(args.get("key") or "").strip()
    value = str(args.get("value") or "").strip()
    mem_type = _MEMORY_KIND_MAP.get(kind)
    if mem_type is None:
        return _err(f"kind 必须是 {sorted(_MEMORY_KIND_MAP)} 之一")
    if not key or not value:
        return _err("key 和 value 都不能为空")
    payload: Any = value
    if mem_type == "important_date":
        note = str(args.get("note") or "").strip()
        payload = {"date": value, "note": note or None}
    try:
        changed = memory.remember_fact(mem_type, key, payload,
                                       retention=args.get('retention'), recurrence=args.get('recurrence'))
    except Exception as exc:  # noqa: BLE001
        return _err(f"写入记忆失败：{exc}")
    if not changed:
        return _ok(f"「{key}」已有相同或更可信的记录，未覆盖。")
    return _ok(f"已记住：{key} → {value}（已保存，后续按相关性和时效使用）")


def tool_recall_group_memory(args: dict[str, Any]) -> ToolResult:
    from personai.memory.recall import is_group_conversation
    if not is_group_conversation():
        return _err('群记忆范围不可用，未读取任何私人记忆。')
    return tool_recall_memory(args, episodes_only=True)


def tool_recall_memory(args: dict[str, Any], *, episodes_only: bool = False) -> ToolResult:
    """按关键词搜长期记忆——提示词只自动带最近几条,更早的用它找。"""
    from personai.memory import facts as memory

    query = str(args.get("query") or "").strip()
    if not query:
        return _err("query 不能为空")
    try:
        from personai.memory.recall import is_group_conversation, recall
        # Group routes share only that group's episode scope. The legacy fact
        # store is owner-wide, so never expose it to group members.
        hits = [] if episodes_only or is_group_conversation() else memory.search_memory(query)
        for item in recall(query, limit=4):
            hits.append(f"- [过往对话 {item['created_at']}，{item['channel']}，"
                        f"会话 {item['session_id']} / 轮次 {item['turn_id']}] "
                        f"用户当时说：{item['user']}；助手当时回复（未核实）：{item['assistant']}")
    except Exception as exc:  # noqa: BLE001
        return _err(f"搜索记忆失败：{exc}")
    if not hits:
        return _ok(f"长期记忆里没有与「{query}」相关的内容。")
    return _ok("找到这些相关记忆：\n" + "\n".join(hits))


def register_builtin_tools(
    registry: ToolRegistry,
    *,
    config: Optional[ToolsConfig] = None,
) -> ToolRegistry:
    """Register the default read-only tool set."""
    # 不在这里快照配置：生产环境 config 为 None，handler 每次调用都重新读，
    # 这样桌宠刚经用户确认加进工作区的目录，同一轮后续的 read_file 就能用。
    # 显式传入 config 的测试与嵌入式调用仍固定使用传入的那份。

    registry.register(
        ToolSpec(capabilities=ToolCapabilities(data=('memory.write',)),
            name="save_memory",
            description=(
                "把用户希望长期记住的信息写进持久记忆（跨对话保留，按相关性和时效注入）。"
                "用户说「记住…」、给出常用网站/链接、表达称呼或回答风格偏好、"
                "提到生日纪念日等重要日子时立即调用。"
                "kind：preference=偏好/称呼/风格，habit=生活习惯，"
                "date=重要日期（一次性日期填 YYYY-MM-DD；每年重复可填 MM-DD，并指定 recurrence；不猜年份），"
                "knowledge=事实/网站/结论；project=项目状态（默认30天，固定架构用stable）；emotion=情绪（7天）。"
                "retention=stable只用于稳定偏好或用户明确要求长期保留的信息；临时事项用temporary，普通知识用normal。"
                "只在用户真实陈述或确认时保存，不能把模型自行回忆作为新证据重复保存。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": ["preference", "habit", "date", "knowledge", "project", "emotion"],
                        "description": "记忆类别",
                    },
                    "key": {
                        "type": "string",
                        "description": "这条记忆叫什么，如「常用的 API 文档站」「对话称呼」",
                    },
                    "value": {
                        "type": "string",
                        "description": "记忆内容，如 URL、偏好描述、日期",
                    },
                    "note": {
                        "type": "string",
                        "description": "仅 kind=date 时可选的备注",
                    },
                    "retention": {"type": "string", "enum": ["stable", "temporary", "normal"],
                                  "description": "稳定信息、临时状态或普通知识；不降低事实置信度"},
                    "recurrence": {"type": "string", "enum": ["yearly", "once", "unknown"],
                                   "description": "仅日期：每年重复、一次性或周期未确认"},
                },
                "required": ["kind", "key", "value"],
                "additionalProperties": False,
            },
            handler=tool_save_memory,
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(data=('memory.read',)),
            name="recall_memory",
            description=(
                "搜索长期记忆（偏好/习惯/网站/结论/日期和带来源的过往对话）。"
                "提示词里只自动带最近几条；用户问「我之前跟你说过的那个网站/"
                "我上次说的…」或你不确定是否记过时，先用它查。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "搜索关键词"},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            handler=tool_recall_memory,
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(data=('system.read',)),
            name="get_system_status",
            description=(
                "读取本机系统状态：当前日期时间与星期、时区、系统版本、开机时长、"
                "CPU/内存/磁盘占用、电池电量。"
                "用于回答「今天几号/现在几点/电脑现在什么状态」。只读，不含进程列表。"
            ),
            parameters={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            handler=tool_get_system_status,
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(data=('perception.read',)),
            name="get_screen_summary",
            description=(
                "读取本地屏幕感知的最新摘要（vision-context）。"
                "用于回答用户「我在干什么/屏幕上是什么」。只读，不截新图。"
            ),
            parameters={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            handler=tool_get_screen_summary,
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(data=('perception.read',)),
            name="get_code_context",
            description=(
                "读取本地代码监听的最近改动摘要（code-context）。"
                "用于了解用户正在编辑的项目与文件。只读。"
            ),
            parameters={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            handler=tool_get_code_context,
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(filesystem='read'), file_targets=path_read,
            name="list_files",
            description="列出指定本地目录内容；支持绝对路径或相对工作区的路径，受当前读取策略和敏感路径过滤限制。",
            parameters={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "本地目录的绝对路径或相对工作区根的路径，默认 '.'",
                    },
                    "glob": {
                        "type": "string",
                        "description": "文件名 glob，默认 '*'",
                    },
                },
                "additionalProperties": False,
            },
            handler=lambda args: tool_list_files(args, config=config),
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(filesystem='read'), file_targets=path_read,
            name="read_file",
            description=(
                "读取指定本地文本文件的一段行（带行号），支持绝对路径或相对工作区的路径。"
                "普通文件权限下禁止读取密钥与 .personai 敏感文件。正文中识别出的密码、令牌值显示为 [REDACTED]，不要推测或复述原值。单文件有大小上限。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "本地文件的绝对路径或相对工作区根的路径"},
                    "start_line": {
                        "type": "integer",
                        "description": "起始行（1-based），默认 1",
                    },
                    "max_lines": {
                        "type": "integer",
                        "description": "最多返回行数，默认 200，最大 400",
                    },
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            handler=lambda args: tool_read_file(args, config=config),
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(filesystem='read'), file_targets=path_read,
            name="search_workspace",
            description=(
                "在指定本地目录的文本文件中搜索关键词（大小写不敏感；空格分隔多个词，"
                "命中词越多的文件排越前），返回 path:line: snippet。"
                "查学习资料优先用 search_study。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "关键词，空格分隔多个"},
                    "path": {
                        "type": "string",
                        "description": "搜索目录的绝对路径或相对工作区的路径，默认工作区根",
                    },
                    "max_hits": {"type": "integer", "description": "最多命中条数"},
                    "per_file": {
                        "type": "integer",
                        "description": "每个文件最多返回几行，默认 3",
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            handler=lambda args: tool_search_workspace(args, config=config),
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(filesystem='read'), file_targets=study_read,
            name="search_study",
            description=(
                "在 study/ 学习资料（教材、讲义、真题笔记）里按相关度检索，"
                "返回最相关的几段原文，带文件路径、行号和来源页码。"
                "用户问考试内容、概念定义、公式、例题时先用它查，再据原文回答并注明来源；"
                "查不到就如实说教材里没有。query 写核心术语（如「洛必达法则 条件」），"
                "不要整句照抄。subject 可按科目目录名过滤（如 数学、英语）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "核心术语，可多个"},
                    "subject": {
                        "type": "string",
                        "description": "科目/子目录名过滤，可选",
                    },
                    "limit": {"type": "integer", "description": "最多返回片段数，默认 5，最大 10"},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            handler=lambda args: tool_search_study(args, config=config),
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(filesystem='read-write'), file_targets=study_import,
            name="import_study_material",
            description=(
                "把用户电脑上的 PDF 或 Markdown 资料（文件或整个文件夹）转成可检索的"
                "学习笔记，存进 study/ 目录。用户说「把这个 PDF 给你」「导入这份教材」"
                "「学一下这个文件夹的资料」并给出路径时调用。必须问清科目"
                "（数学/英语/计算机基础/英语四级等）。导入后 search_study 就能查到。"
                "路径与科目明确后直接调用；由运行时检查会话写入权限并发起必要审批，不要先口头询问确认。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "PDF/MD 文件或文件夹的完整路径",
                    },
                    "subject": {
                        "type": "string",
                        "description": "科目名，决定落到 study/<集合>/<科目>/ 哪个子目录",
                    },
                    "collection": {
                        "type": "string",
                        "description": "资料集合名，默认「学习」；可按课程或主题分开",
                    },
                    "engine": {
                        "type": "string",
                        "enum": ["auto", "mineru", "pypdf"],
                        "description": "PDF 解析引擎。默认 auto：装了 MinerU 就用（公式转 LaTeX），否则 pypdf 只抽文字层",
                    },
                },
                "required": ["path", "subject"],
                "additionalProperties": False,
            },
            handler=tool_import_study_material,
            requires_confirmation=True,
            risk="medium",
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(data=('knowledge.read',)),
            name="search_knowledge",
            description="搜索用户 knowledge/ 笔记与决策卡（讨论收敛沉淀）。",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "主题或关键词"},
                    "limit": {"type": "integer", "description": "最多返回条数"},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            handler=tool_search_knowledge,
        ),
        replace=True,
    )
    # ── UI Automation 只读工具（游戏自动游玩等场景）──
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(data=('perception.read',), desktop=True),
            name="detect_game_state",
            description=(
                "识别当前游戏窗口的状态（对话/选项/CG/菜单/卡死）。"
                "结合 vision 摘要和 OCR 文字识别，返回状态类型和元数据（如选项列表）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "window_title": {
                        "type": "string",
                        "description": "窗口标题正则（如 'DDLC'），省略时使用前台窗口",
                    },
                },
                "additionalProperties": False,
            },
            handler=tool_detect_game_state,
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(data=('perception.read',), desktop=True),
            name="ocr_extract_text",
            description=(
                "OCR 提取屏幕区域的文字（返回文本+置信度+边界框）。"
                "用于识别游戏选项、按钮文字等。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "window_title": {
                        "type": "string",
                        "description": "窗口标题正则，省略时截取前台窗口",
                    },
                    "region": {
                        "type": "object",
                        "description": "截取区域 {x, y, width, height}（相对窗口），省略时全窗口",
                        "properties": {
                            "x": {"type": "integer"},
                            "y": {"type": "integer"},
                            "width": {"type": "integer"},
                            "height": {"type": "integer"},
                        },
                    },
                },
                "additionalProperties": False,
            },
            handler=tool_ocr_extract_text,
        ),
        replace=True,
    )
    return registry
