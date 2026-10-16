"""把 PDF / Markdown 资料转成 study/ 下桌宠能检索的笔记（核心逻辑）。

命令行入口在 tools/study_ingest.py；桌宠内的 import_study_material 工具和
拖拽导入也走这里，三条路共用一套切分与落盘。

为什么要转:
  1. 桌宠读不了 PDF —— read_file / search_study 都是纯文本工具;
  2. 就算转成 md,也不该塞进 knowledge/ —— 那里每轮都会注入,几百篇教材
     会撑爆提示词。study/ 下的内容只在 search_study 命中时才被读到。

切分策略:按页累积到 max_chars 就切一篇,不在一页中间断开。这样每篇自带
页码,桌宠引用时能说清"第几页"。文件名 <原名>-<序号>.md,便于按顺序读。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from personai.config import get_app_root, load_app_config
from personai.common.log import get_logger

__all__ = ["get_app_root", "ingest_paths", "IngestReport", "study_root", "StudyConfig"]

_log = get_logger("study_ingest")

STUDY_DIR_NAME = "study"
DEFAULT_COLLECTION = "学习"

# 单篇目标长度。read_file 的上限是 100KB,这里远低于它;切小一点的目的是让
# 命中片段落在更窄的上下文里,读起来更省 token。
DEFAULT_MAX_CHARS = 6000

SUPPORTED_SUFFIXES = frozenset({".pdf", ".md", ".markdown"})

ENGINE_AUTO = "auto"
ENGINE_PYPDF = "pypdf"
ENGINE_MINERU = "mineru"
ENGINES = (ENGINE_AUTO, ENGINE_PYPDF, ENGINE_MINERU)

# MinerU 独立 venv 的目录名(它要 Python 3.10-3.12,和主 venv 的 3.13 不兼容)
MINERU_VENV_DIR = "venv-mineru"
# content_list 里这些块是页眉页脚水印,进正文只会污染检索("把热爱做到极致"每页一遍)
_MINERU_SKIP_TYPES = frozenset({"header", "footer", "page_number", "aside_text", "page_footnote"})

_UNSAFE_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_HTML_TAG_RE = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class StudyConfig:
    """app-config.json 的 study 段。

    engine: auto = 装了 MinerU 就用它,否则 pypdf;mineru = 强制(没装报错);pypdf = 强制。
    mineru_command: 可执行文件路径;空则依次找 <app>/venv-mineru/Scripts/mineru(.exe)、PATH。
    mineru_backend: pipeline 最稳(CPU 可跑,支持 -l ch);hybrid-engine 要 8GB 显存。
    """

    engine: str = ENGINE_AUTO
    mineru_command: str = ""
    mineru_backend: str = "pipeline"
    mineru_lang: str = "ch"
    mineru_timeout_seconds: float = 1800.0


def load_study_config(cfg: Optional[dict] = None) -> StudyConfig:
    root_cfg = cfg if isinstance(cfg, dict) else load_app_config()
    section = root_cfg.get("study") if isinstance(root_cfg, dict) else None
    if not isinstance(section, dict):
        section = {}
    engine = str(section.get("pdfEngine") or ENGINE_AUTO).strip().lower()
    if engine not in ENGINES:
        engine = ENGINE_AUTO
    try:
        timeout = float(section.get("mineruTimeoutSeconds") or 1800.0)
    except (TypeError, ValueError):
        timeout = 1800.0
    return StudyConfig(
        engine=engine,
        mineru_command=str(section.get("mineruCommand") or "").strip(),
        mineru_backend=str(section.get("mineruBackend") or "pipeline").strip() or "pipeline",
        mineru_lang=str(section.get("mineruLang") or "ch").strip() or "ch",
        mineru_timeout_seconds=max(60.0, min(timeout, 4 * 3600.0)),
    )


def study_root() -> Path:
    return get_app_root() / STUDY_DIR_NAME


def _safe_stem(name: str) -> str:
    """把文件名压成安全的短名。中文保留,只去掉文件系统不认的字符。"""
    cleaned = _UNSAFE_NAME_RE.sub("_", str(name or "")).strip(" .")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned[:80] or "untitled"


def _safe_dir_name(name: str) -> str:
    """科目/集合名 → 单层目录名。去掉分隔符和 .. ,防止写到 study/ 之外。"""
    value = _UNSAFE_NAME_RE.sub("_", str(name or "")).strip(" .")
    value = re.sub(r"\s+", " ", value)
    value = value.replace("..", "_").strip(" ._")
    return value[:40] or "未分类"


def _pdf_pages(path: Path) -> tuple[list[str], str]:
    """pypdf 抽文字层。返回 (每页正文, 标题)。读不了就抛,由调用方报错。

    只抽文字层:公式、上下标、双栏会乱。数学资料优先走 MinerU(见 _pdf_pages_mineru)。
    """
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # noqa: BLE001
        raise RuntimeError(
            "缺少 pypdf，先运行：uv sync --locked --extra study"
        ) from exc

    reader = PdfReader(str(path))
    if getattr(reader, "is_encrypted", False):
        try:
            reader.decrypt("")  # 空密码能开的加密 PDF 很常见
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"PDF 已加密且无法用空密码打开：{path.name}") from exc

    pages: list[str] = []
    for page in reader.pages:
        try:
            pages.append(page.extract_text() or "")
        except Exception:  # noqa: BLE001 — 单页坏不该毁掉整本
            pages.append("")
    title = ""
    try:
        meta_title = (reader.metadata or {}).get("/Title") or ""
        title = str(meta_title).strip()
    except Exception:  # noqa: BLE001
        title = ""
    return pages, title


# ── MinerU 引擎:版面分析 + 公式识别,公式出 LaTeX,双栏按阅读顺序 ──


def find_mineru_command(cfg: Optional[StudyConfig] = None) -> Optional[str]:
    """定位 mineru 可执行文件。配置 > <app>/venv-mineru > PATH。找不到返回 None。"""
    cfg = cfg or load_study_config()
    if cfg.mineru_command:
        p = Path(cfg.mineru_command).expanduser()
        if p.is_file():
            return str(p)
        found = shutil.which(cfg.mineru_command)
        if found:
            return found
        return None
    venv_bin = get_app_root() / MINERU_VENV_DIR / ("Scripts" if os.name == "nt" else "bin")
    for name in ("mineru.exe", "mineru"):
        candidate = venv_bin / name
        if candidate.is_file():
            return str(candidate)
    return shutil.which("mineru")


def _render_content_block(block: dict) -> str:
    """把 content_list 里一个块渲染成 markdown 文本;不该进正文的返回空串。"""
    kind = str(block.get("type") or "")
    if kind in _MINERU_SKIP_TYPES:
        return ""
    if kind == "list":
        items = block.get("list_items")
        if isinstance(items, list):
            lines = [str(i).strip() for i in items if str(i).strip()]
            return "\n".join(f"- {line}" for line in lines)
        return str(block.get("text") or "").strip()
    if kind == "table":
        body = str(block.get("table_body") or "")
        caption = " ".join(str(c) for c in (block.get("table_caption") or []) if c)
        rows: list[str] = []
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", body, flags=re.S | re.I):
            cells = [
                _HTML_TAG_RE.sub("", c).strip()
                for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, flags=re.S | re.I)
            ]
            if cells:
                rows.append("| " + " | ".join(cells) + " |")
        text = "\n".join(rows) if rows else _HTML_TAG_RE.sub(" ", body).strip()
        return f"{caption}\n{text}".strip() if caption else text
    if kind in ("image", "chart"):
        caption = " ".join(str(c) for c in (block.get("image_caption") or []) if c)
        return f"[图] {caption}".strip() if caption else ""
    if kind == "code":
        code = str(block.get("code_body") or block.get("text") or "").strip()
        return f"```\n{code}\n```" if code else ""
    # text / equation / 其它带 text 的块。equation 的 text 已是 $$...$$
    text = str(block.get("text") or "").strip()
    if not text:
        return ""
    level = block.get("text_level")
    try:
        level = int(level or 0)
    except (TypeError, ValueError):
        level = 0
    if kind == "text" and 1 <= level <= 6:
        return "#" * level + " " + text
    return text


def content_list_to_pages(blocks: list) -> list[str]:
    """把 MinerU 的 content_list(阅读顺序、带 page_idx)按页重组成文本。

    页数取最大 page_idx+1;中间空页保留空串,这样页码和原 PDF 对得上。
    """
    per_page: dict[int, list[str]] = {}
    max_idx = -1
    for block in blocks:
        if not isinstance(block, dict):
            continue
        try:
            idx = int(block.get("page_idx", 0) or 0)
        except (TypeError, ValueError):
            idx = 0
        max_idx = max(max_idx, idx)
        rendered = _render_content_block(block)
        if rendered:
            per_page.setdefault(idx, []).append(rendered)
    return ["\n\n".join(per_page.get(i, [])) for i in range(max_idx + 1)]


def _mineru_env() -> dict[str, str]:
    """MinerU 子进程的环境变量。

    - 模型源默认 modelscope:国内 huggingface 拉不动。
    - 回环绕过代理:mineru 命令会在本机起一个 mineru-api 再用 httpx 连它,
      httpx 在 Windows 会读系统代理(注册表)但不认 ProxyOverride,于是连
      127.0.0.1 也走代理,代理回 502,mineru 报「local api 不健康」直接失败。
      把注册表代理镜像到 HTTP(S)_PROXY(下载模型仍走代理),再用 NO_PROXY
      放行本机。
    - 首启超时放宽:Windows 上 mineru-api 冷启动 import torch/模型要一分多钟,
      默认时限太紧。
    """
    env = dict(os.environ)
    env.setdefault("MINERU_MODEL_SOURCE", "modelscope")
    env.setdefault("MINERU_LOCAL_API_STARTUP_TIMEOUT_SECONDS", "600")
    try:
        from urllib.request import getproxies

        system_proxies = getproxies()
    except Exception:  # noqa: BLE001
        system_proxies = {}
    for scheme in ("http", "https"):
        url = system_proxies.get(scheme)
        if url and not any(k.lower() == f"{scheme}_proxy" for k in env):
            env[f"{scheme.upper()}_PROXY"] = url if "://" in url else f"http://{url}"
    loopback = "127.0.0.1,localhost"
    for key in ("NO_PROXY", "no_proxy"):
        current = env.get(key, "")
        parts = [p.strip() for p in current.split(",") if p.strip()]
        for host in loopback.split(","):
            if host not in parts:
                parts.append(host)
        env[key] = ",".join(parts)
    return env


def _run_mineru(path: Path, out_dir: Path, command: str, cfg: StudyConfig) -> None:
    args = [
        command,
        "-p", str(path),
        "-o", str(out_dir),
        "-b", cfg.mineru_backend,
        "-m", "auto",
        "-f", "true",
        "-t", "true",
    ]
    if cfg.mineru_backend == "pipeline" and cfg.mineru_lang:
        args += ["-l", cfg.mineru_lang]
    env = _mineru_env()
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    _log.info("MinerU 开始: %s (backend=%s)", path.name, cfg.mineru_backend)
    proc = subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=cfg.mineru_timeout_seconds,
        env=env,
        **kwargs,
    )
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-5:]
        raise RuntimeError("MinerU 退出码 %d：%s" % (proc.returncode, " | ".join(tail) or "无输出"))
    # mineru 的 CLI 在 local api 起不来时打 "Error: ..." 却仍以 0 退出,
    # 只能靠有没有产出来判断——由调用方 _pdf_pages_mineru 检查结果文件
    combined = (proc.stderr or "") + (proc.stdout or "")
    if "Error:" in combined and not any(out_dir.rglob("*.md")):
        tail = [line for line in combined.splitlines() if line.strip().startswith("Error")][-1:]
        raise RuntimeError("MinerU 报错：" + (" | ".join(tail) or "未知"))


def _pdf_pages_mineru(path: Path, cfg: StudyConfig, command: str) -> tuple[list[str], str]:
    """MinerU 跑一份 PDF → 按页文本。优先读 content_list(带页码),没有就整篇 md 当一页。"""
    with tempfile.TemporaryDirectory(prefix="personai-mineru-") as tmp:
        out_dir = Path(tmp)
        _run_mineru(path, out_dir, command, cfg)
        lists = sorted(out_dir.rglob("*_content_list.json"))
        if lists:
            blocks = json.loads(lists[0].read_text("utf-8"))
            if not isinstance(blocks, list):
                raise RuntimeError("MinerU content_list 格式异常")
            pages = content_list_to_pages(blocks)
            if not any(p.strip() for p in pages):
                raise RuntimeError("MinerU 没识别出任何文字")
            return pages, ""
        mds = sorted(p for p in out_dir.rglob("*.md"))
        if mds:
            text = mds[0].read_text("utf-8", errors="replace").strip()
            if text:
                return [text], ""
        raise RuntimeError("MinerU 没有产出结果文件")


def resolve_engine(
    requested: str = ENGINE_AUTO, cfg: Optional[StudyConfig] = None
) -> tuple[str, Optional[str]]:
    """决定用哪个引擎。返回 (引擎名, mineru 命令或 None)。

    auto:装了 MinerU 用 MinerU;mineru:强制,没装抛 RuntimeError;pypdf:强制。
    """
    cfg = cfg or load_study_config()
    engine = (requested or cfg.engine or ENGINE_AUTO).strip().lower()
    if engine not in ENGINES:
        engine = ENGINE_AUTO
    if engine == ENGINE_AUTO:
        engine = cfg.engine if cfg.engine != ENGINE_AUTO else ENGINE_AUTO
    if engine == ENGINE_PYPDF:
        return ENGINE_PYPDF, None
    command = find_mineru_command(cfg)
    if command:
        return ENGINE_MINERU, command
    if engine == ENGINE_MINERU:
        raise RuntimeError(
            "没找到 MinerU。运行 tools\\setup_mineru.ps1 安装，"
            "或在 app-config.json 的 study.mineruCommand 里填它的路径。"
        )
    return ENGINE_PYPDF, None


def _chunk_pages(pages: list[str], max_chars: int) -> list[tuple[int, int, str]]:
    """把页文本按累积长度切段,返回 [(起始页, 结束页, 正文)]。页码从 1 开始。"""
    chunks: list[tuple[int, int, str]] = []
    buf: list[str] = []
    size = 0
    start = 1
    for index, text in enumerate(pages, start=1):
        body = text.strip()
        if not body:
            continue
        if not buf:
            start = index
        buf.append(body)
        size += len(body)
        if size >= max_chars:
            chunks.append((start, index, "\n\n".join(buf)))
            buf, size = [], 0
    if buf:
        chunks.append((start, len(pages), "\n\n".join(buf)))
    return chunks


def _write_note(
    out_dir: Path,
    stem: str,
    index: int,
    total: int,
    body: str,
    source: str,
    page_range: str,
    dry_run: bool,
    engine: str = "",
) -> Path:
    suffix = f"-{index:02d}" if total > 1 else ""
    path = out_dir / f"{stem}{suffix}.md"
    head = f"# {stem}"
    if total > 1:
        head += f"（{index}/{total}）"
    meta = f"> 来源：{source}"
    if page_range:
        meta += f" · {page_range}"
    if engine:
        # 标出引擎:回头看笔记质量不好时,一眼知道是 pypdf 抽的还是 MinerU 抽的
        meta += f" · 引擎：{engine}"
    content = f"{head}\n\n{meta}\n\n{body.strip()}\n"
    if not dry_run:
        path.write_text(content, encoding="utf-8")
    return path


def _ingest_pdf(
    path: Path,
    out_dir: Path,
    max_chars: int,
    dry_run: bool,
    *,
    engine: str = ENGINE_PYPDF,
    mineru_command: Optional[str] = None,
    cfg: Optional[StudyConfig] = None,
    warnings: Optional[list[str]] = None,
) -> tuple[list[Path], str]:
    """转一份 PDF。返回 (写出的笔记, 实际用的引擎)。

    MinerU 失败(超时/退出码非零/没产出)回退 pypdf,并把原因记进 warnings——
    用户得知道这份是降级抽的,公式可能不对。
    """
    used = engine
    if engine == ENGINE_MINERU and mineru_command:
        try:
            pages, title = _pdf_pages_mineru(path, cfg or load_study_config(), mineru_command)
        except subprocess.TimeoutExpired:
            used = ENGINE_PYPDF
            msg = f"{path.name}: MinerU 超时，已回退 pypdf（公式可能乱码）"
            _log.warning(msg)
            if warnings is not None:
                warnings.append(msg)
            pages, title = _pdf_pages(path)
        except Exception as exc:  # noqa: BLE001
            used = ENGINE_PYPDF
            msg = f"{path.name}: MinerU 失败（{exc}），已回退 pypdf（公式可能乱码）"
            _log.warning(msg)
            if warnings is not None:
                warnings.append(msg)
            pages, title = _pdf_pages(path)
    else:
        used = ENGINE_PYPDF
        pages, title = _pdf_pages(path)
    chunks = _chunk_pages(pages, max_chars)
    if not chunks:
        raise RuntimeError("没抽出任何文字（扫描版 PDF 需要先 OCR，或改用 MinerU 引擎）")
    stem = _safe_stem(title or path.stem)
    label = "MinerU" if used == ENGINE_MINERU else "pypdf"
    written = []
    for index, (start, end, body) in enumerate(chunks, start=1):
        note = _write_note(
            out_dir, stem, index, len(chunks), body,
            source=path.name, page_range=f"第 {start}-{end} 页", dry_run=dry_run,
            engine=label,
        )
        written.append(note)
    return written, used


def _ingest_markdown(path: Path, out_dir: Path, max_chars: int, dry_run: bool) -> list[Path]:
    text = path.read_text("utf-8", errors="replace")
    # 按二级标题切,切不动再按长度切:md 资料本来就有结构,别浪费
    sections = re.split(r"\n(?=##\s+)", text)
    if len(sections) <= 1 and len(text) > max_chars:
        sections = [
            text[i : i + max_chars] for i in range(0, len(text), max_chars)
        ]
    stem = _safe_stem(path.stem)
    written = []
    for index, body in enumerate(sections, start=1):
        if not body.strip():
            continue
        note = _write_note(
            out_dir, stem, index, len(sections), body,
            source=path.name, page_range="", dry_run=dry_run,
        )
        written.append(note)
    return written


def _collect(target: Path) -> list[Path]:
    if target.is_file():
        return [target] if target.suffix.lower() in SUPPORTED_SUFFIXES else []
    if not target.is_dir():
        return []
    return [
        p for p in sorted(target.rglob("*"))
        if p.is_file() and p.suffix.lower() in SUPPORTED_SUFFIXES
    ]


@dataclass
class IngestReport:
    out_dir: Path
    notes: list[Path] = field(default_factory=list)
    # (源文件名, 生成篇数)
    converted: list[tuple[str, int]] = field(default_factory=list)
    # (源文件名, 错误)
    failed: list[tuple[str, str]] = field(default_factory=list)
    # 源文件名 → 实际引擎(pypdf / mineru);md 源不记
    engines: dict[str, str] = field(default_factory=dict)
    # 降级、超时等不致命的提示
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.converted)

    @property
    def used_pypdf_for_pdf(self) -> bool:
        return any(e == ENGINE_PYPDF for e in self.engines.values())


def ingest_paths(
    targets: list[Path],
    *,
    subject: str,
    collection: str = DEFAULT_COLLECTION,
    out_root: Optional[Path] = None,
    max_chars: int = DEFAULT_MAX_CHARS,
    dry_run: bool = False,
    engine: str = ENGINE_AUTO,
    on_file: Optional[Callable[[Path, list[Path]], None]] = None,
) -> IngestReport:
    """把若干文件/目录转进 <out_root>/<collection>/<subject>/。

    out_root 默认 study/。单个文件失败记进 report.failed,不中断整批。
    没有可转文件时 report.converted 与 failed 都为空。
    engine: auto / mineru / pypdf,见 resolve_engine;强制 mineru 但没装 → 整批失败记录。
    """
    root = Path(out_root) if out_root is not None else study_root()
    out_dir = root / _safe_dir_name(collection) / _safe_dir_name(subject)
    report = IngestReport(out_dir=out_dir)

    files: list[Path] = []
    for target in targets:
        files.extend(_collect(Path(target).expanduser()))
    if not files:
        return report

    cfg = load_study_config()
    pdf_engine, mineru_command = ENGINE_PYPDF, None
    if any(f.suffix.lower() == ".pdf" for f in files):
        try:
            pdf_engine, mineru_command = resolve_engine(engine, cfg)
        except RuntimeError as exc:
            for f in files:
                if f.suffix.lower() == ".pdf":
                    report.failed.append((f.name, str(exc)))
            files = [f for f in files if f.suffix.lower() != ".pdf"]
            if not files:
                return report
    if not dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)

    for path in files:
        try:
            if path.suffix.lower() == ".pdf":
                notes, used = _ingest_pdf(
                    path, out_dir, max_chars, dry_run,
                    engine=pdf_engine, mineru_command=mineru_command, cfg=cfg,
                    warnings=report.warnings,
                )
                report.engines[path.name] = used
            else:
                notes = _ingest_markdown(path, out_dir, max_chars, dry_run)
        except Exception as exc:  # noqa: BLE001 — 单个文件坏不该中断整批
            report.failed.append((path.name, str(exc)))
            _log.warning("转换失败 %s: %s", path.name, exc)
            continue
        if notes:
            report.notes.extend(notes)
            report.converted.append((path.name, len(notes)))
        if on_file is not None:
            on_file(path, notes)

    if report.notes and not dry_run:
        try:
            from personai.learning import study_index

            study_index.invalidate_cache()
        except Exception:  # noqa: BLE001
            pass
    return report
