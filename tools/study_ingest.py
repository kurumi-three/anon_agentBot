"""把 PDF / Markdown 资料转成桌宠能按需读取的笔记。

为什么要转:
  1. 桌宠读不了 PDF —— read_file 是纯文本工具,PDF 是二进制;
  2. 就算转成 md,也不该塞进 knowledge/ —— 那里每轮对话都会重读全部文件
     (knowledge_loader 没有缓存),几百篇教材会让每条消息都变慢。

所以这里把资料落到 study/ 下,由 read_file / search_workspace 按需读取;
knowledge/ 和 pack 只放短而精的考纲、评分标准、答题模板。

切分策略:按页累积到 max_chars 就切一篇,不在一页中间断开。这样每篇自带
页码,桌宠引用时能说清"第几页"。文件名保持 <原名>-<序号>.md,便于按顺序读。

用法:
    python tools/study_ingest.py <文件或目录> --subject 数学
    python tools/study_ingest.py <目录> --subject 英语 --out study/专升本/英语四级
    python tools/study_ingest.py --dry-run <目录> --subject 计算机基础
"""
from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "study" / "专升本"

# 单篇目标长度。read_file 的上限是 100KB,这里远低于它;切小一点的目的是让
# search_workspace 的命中片段落在更窄的上下文里,读起来更省 token。
DEFAULT_MAX_CHARS = 6000

_UNSAFE_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _safe_stem(name: str) -> str:
    """把文件名压成安全的短名。中文保留,只去掉文件系统不认的字符。"""
    cleaned = _UNSAFE_NAME_RE.sub("_", str(name or "")).strip(" .")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned[:80] or "untitled"


def _pdf_pages(path: Path) -> tuple[list[str], str]:
    """返回 (每页正文, 标题)。读不了就抛,由调用方报错。"""
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # noqa: BLE001
        raise RuntimeError(
            "缺少 pypdf，先运行：venv\\Scripts\\python.exe -m pip install pypdf"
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
) -> Path:
    suffix = f"-{index:02d}" if total > 1 else ""
    path = out_dir / f"{stem}{suffix}.md"
    head = f"# {stem}"
    if total > 1:
        head += f"（{index}/{total}）"
    meta = f"> 来源：{source}"
    if page_range:
        meta += f" · {page_range}"
    content = f"{head}\n\n{meta}\n\n{body.strip()}\n"
    if not dry_run:
        path.write_text(content, encoding="utf-8")
    return path


def _ingest_pdf(path: Path, out_dir: Path, max_chars: int, dry_run: bool) -> list[Path]:
    pages, title = _pdf_pages(path)
    chunks = _chunk_pages(pages, max_chars)
    if not chunks:
        print(f"  ! {path.name}: 没抽出任何文字（扫描版 PDF 需要 OCR，本脚本不处理）")
        return []
    stem = _safe_stem(title or path.stem)
    written = []
    for index, (start, end, body) in enumerate(chunks, start=1):
        note = _write_note(
            out_dir, stem, index, len(chunks), body,
            source=path.name, page_range=f"第 {start}-{end} 页", dry_run=dry_run,
        )
        written.append(note)
    return written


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
        return [target]
    if not target.is_dir():
        return []
    files = [
        p for p in sorted(target.rglob("*"))
        if p.is_file() and p.suffix.lower() in {".pdf", ".md", ".markdown"}
    ]
    return files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="把 PDF/Markdown 资料转成桌宠可读的笔记",
    )
    parser.add_argument("target", help="要转换的文件或目录")
    parser.add_argument("--subject", required=True, help="学科名，如 数学")
    parser.add_argument("--out", default="", help=f"输出根目录，默认 {DEFAULT_OUT}")
    parser.add_argument(
        "--max-chars", type=int, default=DEFAULT_MAX_CHARS, help="单篇目标长度"
    )
    parser.add_argument("--dry-run", action="store_true", help="只报计划，不写文件")
    args = parser.parse_args(argv)

    target = Path(args.target).expanduser()
    files = _collect(target)
    if not files:
        print(f"没找到可转换的文件：{target}")
        return 1

    out_root = Path(args.out).expanduser() if args.out else DEFAULT_OUT
    out_dir = out_root / _safe_stem(args.subject)
    if not args.dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)

    print(f"来源：{target}")
    print(f"输出：{out_dir}{'（dry-run，不写盘）' if args.dry_run else ''}")
    print(f"共 {len(files)} 个文件\n")

    total_notes = 0
    failed: list[str] = []
    for path in files:
        try:
            if path.suffix.lower() == ".pdf":
                notes = _ingest_pdf(path, out_dir, args.max_chars, args.dry_run)
            else:
                notes = _ingest_markdown(path, out_dir, args.max_chars, args.dry_run)
        except Exception as exc:  # noqa: BLE001 — 单个文件坏不该中断整批
            failed.append(f"{path.name}: {exc}")
            print(f"  x {path.name}: {exc}")
            continue
        if notes:
            chars = sum(n.stat().st_size for n in notes if n.exists()) if not args.dry_run else 0
            size_note = f"，{chars // 1000}KB" if chars else ""
            print(f"  + {path.name} → {len(notes)} 篇{size_note}")
            total_notes += len(notes)

    print(f"\n完成：{total_notes} 篇")
    if failed:
        print(f"失败 {len(failed)} 个：")
        for item in failed:
            print(f"  - {item}")
    if total_notes and not args.dry_run:
        try:
            rel = out_root.resolve().relative_to(ROOT).as_posix()
        except ValueError:
            rel = out_root.as_posix()  # 输出到仓库外时给绝对路径
        print("\n下一步：在 .personai/app-config.json 的 tools.allowedPaths 里加上")
        print(f'  "{rel}/"')
        print("桌宠才能用 read_file / search_workspace 读到它们。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
