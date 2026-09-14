"""把 PDF / Markdown 资料转成桌宠能按需读取的笔记（命令行入口）。

核心逻辑在 personai/study_ingest.py，桌宠里的 import_study_material 工具和
拖拽导入也走同一套。这里只做参数解析和打印。

用法:
    python tools/study_ingest.py <文件或目录> --subject 数学
    python tools/study_ingest.py <目录> --subject 英语 --out study/专升本/英语四级
    python tools/study_ingest.py --dry-run <目录> --subject 计算机基础
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from personai.study_ingest import (  # noqa: E402
    DEFAULT_COLLECTION,
    DEFAULT_MAX_CHARS,
    ENGINE_AUTO,
    ENGINES,
    _chunk_pages,
    _collect,
    _ingest_markdown,
    _ingest_pdf,
    _pdf_pages,
    _safe_stem,
    _write_note,
    find_mineru_command,
    ingest_paths,
)

DEFAULT_OUT = ROOT / "study" / DEFAULT_COLLECTION

__all__ = [
    "DEFAULT_MAX_CHARS",
    "DEFAULT_OUT",
    "_chunk_pages",
    "_collect",
    "_ingest_markdown",
    "_ingest_pdf",
    "_pdf_pages",
    "_safe_stem",
    "_write_note",
    "main",
]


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
    parser.add_argument(
        "--engine",
        choices=list(ENGINES),
        default=ENGINE_AUTO,
        help="PDF 引擎：auto=装了 MinerU 就用（默认），mineru=强制，pypdf=只抽文字层",
    )
    args = parser.parse_args(argv)

    target = Path(args.target).expanduser()
    if not _collect(target):
        print(f"没找到可转换的文件：{target}")
        return 1

    # --out 指定的是集合目录(如 study/专升本),科目子目录由 --subject 决定
    if args.out:
        out_root = Path(args.out).expanduser().parent
        collection = Path(args.out).expanduser().name
    else:
        out_root = ROOT / "study"
        collection = DEFAULT_COLLECTION

    print(f"来源：{target}")
    mineru = find_mineru_command()
    if args.engine != "pypdf":
        print(f"MinerU：{mineru or '未安装（运行 tools\\setup_mineru.ps1 安装；本次用 pypdf）'}")

    def _progress(path: Path, notes: list[Path]) -> None:
        if not notes:
            return
        chars = sum(n.stat().st_size for n in notes if n.exists()) if not args.dry_run else 0
        size_note = f"，{chars // 1000}KB" if chars else ""
        print(f"  + {path.name} → {len(notes)} 篇{size_note}")

    report = ingest_paths(
        [target],
        subject=args.subject,
        collection=collection,
        out_root=out_root,
        max_chars=args.max_chars,
        dry_run=args.dry_run,
        engine=args.engine,
        on_file=_progress,
    )
    print(f"输出：{report.out_dir}{'（dry-run，不写盘）' if args.dry_run else ''}")
    for name, used in report.engines.items():
        print(f"  引擎 {name}: {used}")
    for warning in report.warnings:
        print(f"  ! {warning}")
    print(f"\n完成：{len(report.notes)} 篇")
    if report.failed:
        print(f"失败 {len(report.failed)} 个：")
        for name, why in report.failed:
            print(f"  - {name}: {why}")
    if report.notes and not args.dry_run:
        try:
            rel = report.out_dir.resolve().relative_to(ROOT).as_posix()
        except ValueError:
            rel = report.out_dir.as_posix()
        if rel.startswith("study"):
            print("\n完成。桌宠下一次对话时 search_study 会自动重建索引。")
        else:
            print("\n下一步：在 .personai/app-config.json 的 tools.allowedPaths 里加上")
            print(f'  "{rel}/"')
            print("桌宠才能用 read_file / search_workspace 读到它们（search_study 只看 study/）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
