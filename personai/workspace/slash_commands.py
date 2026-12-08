"""Read user-owned prompt templates for the desktop conversation composer."""
from __future__ import annotations

import re
import stat
from os import stat_result
from pathlib import Path
from typing import Any


_NAME = re.compile(r"[a-z][a-z0-9-]{0,47}")
_RESERVED = {"help", "status", "compact"}
_MAX_BYTES = 16 * 1024
_REVIEW = (
    "请审查当前工作区里的改动，列出问题、相关文件位置和建议。"
    "如果没有发现问题，说明检查了什么以及还有哪些不确定之处。\n\n"
    "审查重点（留空时检查正确性与行为回归）：$ARGUMENTS"
)


def _plain(info: stat_result, kind: int) -> bool:
    return stat.S_IFMT(info.st_mode) == kind and not (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _valid_name(name: str) -> bool:
    return _NAME.fullmatch(name) is not None and name not in _RESERVED


def _catalog(folder: Path, exists: bool) -> dict[str, Any]:
    names = {"review"}
    if exists:
        for entry in folder.iterdir():
            if entry.suffix != ".md" or not _valid_name(entry.stem):
                continue
            try:
                if _plain(entry.lstat(), stat.S_IFREG):
                    names.add(entry.stem)
            except FileNotFoundError:
                # The user may be saving/replacing a template during listing.
                continue
    return {"kind": "catalog", "directory": str(folder), "names": sorted(names)}


def _missing(name: str) -> dict[str, Any]:
    return {"kind": "template", "body": _REVIEW} if name == "review" else {"kind": "unknown"}


def slash_commands(data_dir: Path, name: str) -> dict[str, Any]:
    """An empty name lists commands. A valid name reads only its own file."""
    if name and not _valid_name(name):
        return {"kind": "unknown"}
    folder = data_dir.absolute() / "slash-commands"
    try:
        try:
            info = folder.lstat()
        except FileNotFoundError:
            return _missing(name) if name else _catalog(folder, False)
        if not _plain(info, stat.S_IFDIR):
            return {"kind": "error", "error": "命令模板目录必须是普通目录。"}
        if not name:
            return _catalog(folder, True)
        template = folder / f"{name}.md"
        try:
            info = template.lstat()
            if not _plain(info, stat.S_IFREG):
                return {"kind": "error", "error": "命令模板必须是普通 Markdown 文件。"}
            with template.open("rb") as stream:
                data = stream.read(_MAX_BYTES + 1)
        except FileNotFoundError:
            return _missing(name)
        if len(data) > _MAX_BYTES:
            return {"kind": "error", "error": "命令模板超过 16 KiB。"}
        body = data.decode("utf-8-sig").strip()
        if not body:
            return {"kind": "error", "error": "命令模板是空的。"}
        return {"kind": "template", "body": body}
    except UnicodeError:
        return {"kind": "error", "error": "请把命令模板保存为 UTF-8。"}
    except OSError:
        return {"kind": "error", "error": "无法读取命令模板，请检查模板目录和文件。"}
