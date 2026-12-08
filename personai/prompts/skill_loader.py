"""Standalone skills (`SKILL.md` standard, compatible with Claude Code / Codex / DSH).

Directory layout:
    <personai_dir>/skills/<skill-id>/
        SKILL.md            # YAML frontmatter (`name`, `description`) + Markdown instructions
        references/*        # Optional reference docs read on demand via `read_file`
        scripts/*           # Optional helper scripts
        examples/*          # Optional examples

Unlike legacy keyword-stuffed Packs, only `name` + `description` (~50 chars) are
listed in the dynamic prompt when relevant; the model reads `SKILL.md` and any
`references/*` on demand via `read_file`.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import zipfile

from personai.common.log import get_logger
from personai.config import atomic_write_json, get_personai_dir
from personai.security.paths import EXCLUDED_DIRECTORIES, sensitive_path

_log = get_logger(__name__)

MAX_SKILLS = 64
MAX_NAME_CHARS = 64
MAX_DESCRIPTION_CHARS = 500
MAX_LISTED_SKILLS = 8
MAX_SKILL_ARCHIVE_BYTES = 16 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 32 * 1024 * 1024
MAX_ARCHIVE_FILES = 200

_FRONTMATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.DOTALL)
_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    path: str  # Absolute path to SKILL.md for on-demand `read_file`


@dataclass(frozen=True)
class SkillSummary:
    id: str
    name: str
    description: str
    enabled: bool
    directory: str
    path: str
    body: str
    reference_count: int
    script_count: int


def skills_dir(base_dir: Path | None = None) -> Path:
    return (base_dir or get_personai_dir()) / "skills"


def _state_path(base_dir: Path | None = None) -> Path:
    return (base_dir or get_personai_dir()) / "skills-state.json"


def _load_disabled_ids(base_dir: Path | None = None) -> set[str]:
    import json

    try:
        raw = json.loads(_state_path(base_dir).read_text("utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        return set()
    items = raw.get("disabled") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return set()
    return {str(x).strip() for x in items if isinstance(x, str) and str(x).strip()}


def _save_disabled_ids(disabled: set[str], base_dir: Path | None = None) -> None:
    atomic_write_json(_state_path(base_dir), {"disabled": sorted(disabled)})


def _is_symlink_or_reparse(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return True
    if stat.S_ISLNK(info.st_mode):
        return True
    return bool(getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    normalized = text.replace("\r\n", "\n")
    match = _FRONTMATTER.match(normalized)
    if not match:
        return {}, normalized
    values: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip().lower()
        value = value.strip().strip("'\"")
        if key in ("name", "description") and key not in values:
            values[key] = value
    return values, normalized[match.end():].lstrip("\n")


def _count_subfiles(folder: Path, subdirs: tuple[str, ...]) -> int:
    total = 0
    for sub in subdirs:
        target = folder / sub
        if not target.is_dir() or _is_symlink_or_reparse(target):
            continue
        try:
            for item in target.rglob("*"):
                if item.is_file() and not _is_symlink_or_reparse(item):
                    total += 1
        except OSError:
            continue
    return total


def _inspect_skill_dir(entry: Path, disabled: set[str]) -> SkillSummary | None:
    if not entry.is_dir() or _is_symlink_or_reparse(entry):
        return None
    skill_file = entry / "SKILL.md"
    try:
        if not skill_file.is_file() or _is_symlink_or_reparse(skill_file):
            return None
        text = skill_file.read_text("utf-8")
        if len(text) > 100_000:
            _log.warning("技能 %s 正文过大，忽略", entry.name)
            return None
        values, body = _parse_frontmatter(text)
        name = values.get("name") or entry.name
        description = values.get("description", "").strip()
        if not _NAME_RE.match(name):
            _log.warning("技能 %s 名称无效，忽略", entry.name)
            return None
        if not description:
            _log.warning("技能 %s 缺少 description，忽略", entry.name)
            return None
        ref_count = _count_subfiles(entry, ("references", "resources", "examples"))
        script_count = _count_subfiles(entry, ("scripts",))
        return SkillSummary(
            id=entry.name,
            name=name,
            description=description[:MAX_DESCRIPTION_CHARS],
            enabled=entry.name not in disabled,
            directory=str(entry),
            path=str(skill_file),
            body=body,
            reference_count=ref_count,
            script_count=script_count,
        )
    except (OSError, UnicodeError) as exc:
        _log.warning("技能 %s 读取失败（%s）", entry.name, type(exc).__name__)
        return None


def list_skill_summaries(base_dir: Path | None = None) -> list[SkillSummary]:
    """List all valid skills (enabled and disabled) for management UI."""
    root = skills_dir(base_dir)
    if not root.is_dir():
        return []
    disabled = _load_disabled_ids(base_dir)
    try:
        entries = sorted(p for p in root.iterdir() if p.is_dir())
    except OSError as exc:
        _log.warning("skills 目录读取失败（%s）", type(exc).__name__)
        return []
    results: list[SkillSummary] = []
    for entry in entries:
        if len(results) >= MAX_SKILLS:
            _log.warning("技能数量超过 %d，其余忽略", MAX_SKILLS)
            break
        summary = _inspect_skill_dir(entry, disabled)
        if summary is not None:
            results.append(summary)
    return results


def load_skills(base_dir: Path | None = None) -> list[Skill]:
    """Load all enabled skills for prompt indexing."""
    return [
        Skill(name=item.name, description=item.description, path=item.path)
        for item in list_skill_summaries(base_dir)
        if item.enabled
    ]


def set_skill_enabled(skill_id: str, enabled: bool, base_dir: Path | None = None) -> SkillSummary:
    target_id = str(skill_id or "").strip()
    summaries = list_skill_summaries(base_dir)
    current = next((item for item in summaries if item.id == target_id), None)
    if current is None:
        raise ValueError(f"未找到技能：{target_id}")
    disabled = _load_disabled_ids(base_dir)
    if enabled:
        disabled.discard(target_id)
    else:
        disabled.add(target_id)
    _save_disabled_ids(disabled, base_dir)
    updated = _inspect_skill_dir(skills_dir(base_dir) / target_id, disabled)
    if updated is None:
        raise ValueError(f"技能读取失败：{target_id}")
    return updated


def _validate_skill_id(raw_id: str) -> str:
    cleaned = str(raw_id or "").strip()
    if not _NAME_RE.match(cleaned):
        raise ValueError("技能标识仅支持英文字母、数字、连字符(-)与下划线(_)，且须以字母或数字开头")
    return cleaned


_NON_ASCII_WORD_RE = re.compile(r"[^\x00-\x7f]")
_ASCII_TOKEN_RE = re.compile(r"[a-zA-Z0-9]+")


def slugify_skill_id(raw_name: str) -> str:
    """将任意人类技能名（含中文）转为符合 `SKILL.md` 规范的 ASCII 技能 ID。

    - 纯英文/数字名直接规范化为 kebab-case（如 ``PDF Tools v2`` → ``pdf-tools-v2``）。
    - 含中文等非 ASCII 字符时附加确定性 8 位哈希后缀（如 ``写周报`` → ``learned-xxxxxxxx``、
      ``Python 调试技巧`` → ``python-xxxxxxxx``），避免不同中文名撞名，同时保证跨客户端兼容。
    - 长度限制在 56 字符内，为防覆盖重名后缀（``-2``、``-3``…）预留空间。
    """
    cleaned = str(raw_name or "").strip()
    if not cleaned:
        return "learned-skill"

    has_non_ascii = bool(_NON_ASCII_WORD_RE.search(cleaned))
    tokens = [tok.lower() for tok in _ASCII_TOKEN_RE.findall(cleaned)]
    ascii_slug = "-".join(tokens)

    if not has_non_ascii and ascii_slug:
        return ascii_slug[:56].strip("-") or "learned-skill"

    digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:8]
    meaningful = [tok for tok in tokens if len(tok) >= 2 and not tok.isdigit()]
    prefix = "-".join(meaningful) if meaningful else ascii_slug
    prefix = prefix[:40].strip("-")
    if prefix:
        return f"{prefix}-{digest}"
    return f"learned-{digest}"


def _quote_yaml(value: str) -> str:
    single_line = " ".join(str(value or "").splitlines()).strip()
    escaped = single_line.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def save_new_skill_markdown(
    base_id: str,
    description: str,
    body: str,
    base_dir: Path | None = None,
) -> SkillSummary:
    """Atomically create a brand-new `SKILL.md` skill without overwriting existing ones.

    Appends ``-2``, ``-3``, ... when ``base_id`` is already taken. Ensures the
    newly created skill is enabled and passes `_inspect_skill_dir` validation.
    """
    stem = _validate_skill_id(base_id)[:56].rstrip("-_")
    if not stem or not _NAME_RE.match(stem):
        stem = "learned-skill"
    desc = " ".join(str(description or "").splitlines()).strip()[:MAX_DESCRIPTION_CHARS]
    if not desc:
        raise ValueError("请填写技能触发描述（description），以便模型判断何时调用")
    clean_body = str(body or "").replace("\r\n", "\n").strip()
    if len(clean_body) > 90_000:
        raise ValueError("技能正文不能超过 90,000 字符")

    root = skills_dir(base_dir)
    root.mkdir(parents=True, exist_ok=True)

    folder_id = ""
    target_dir: Path | None = None
    for idx in range(1, 1000):
        candidate = stem if idx == 1 else f"{stem}-{idx}"
        cand_dir = root / candidate
        try:
            cand_dir.mkdir(parents=False, exist_ok=False)
        except FileExistsError:
            continue
        folder_id = candidate
        target_dir = cand_dir
        break
    if target_dir is None or not folder_id:
        raise OSError(f"技能标识 {stem!r} 重名过多，无法分配新目录")

    content = (
        "---\n"
        f"name: {folder_id}\n"
        f"description: {_quote_yaml(desc)}\n"
        "---\n\n"
        f"{clean_body}\n"
    )
    skill_file = target_dir / "SKILL.md"
    try:
        skill_file.write_text(content, encoding="utf-8")
        disabled = _load_disabled_ids(base_dir)
        if folder_id in disabled:
            disabled.discard(folder_id)
            _save_disabled_ids(disabled, base_dir)
        summary = _inspect_skill_dir(target_dir, disabled)
        if summary is None:
            raise ValueError("保存后的 SKILL.md 校验未通过")
        return summary
    except Exception:
        shutil.rmtree(target_dir, ignore_errors=True)
        raise


def save_skill_markdown(
    skill_id: str,
    name: str,
    description: str,
    body: str,
    base_dir: Path | None = None,
) -> SkillSummary:
    """Create or update an inline `SKILL.md` skill."""
    folder_id = _validate_skill_id(skill_id or name)
    skill_name = _validate_skill_id(name or folder_id)
    desc = " ".join(str(description or "").splitlines()).strip()[:MAX_DESCRIPTION_CHARS]
    if not desc:
        raise ValueError("请填写技能触发描述（description），以便模型判断何时调用")
    clean_body = str(body or "").replace("\r\n", "\n").strip()
    if len(clean_body) > 90_000:
        raise ValueError("技能正文不能超过 90,000 字符")

    root = skills_dir(base_dir)
    root.mkdir(parents=True, exist_ok=True)
    target_dir = root / folder_id
    if target_dir.exists() and _is_symlink_or_reparse(target_dir):
        raise ValueError("目标技能目录存在符号链接，拒绝写入")
    target_dir.mkdir(parents=True, exist_ok=True)
    content = (
        "---\n"
        f"name: {skill_name}\n"
        f"description: {_quote_yaml(desc)}\n"
        "---\n\n"
        f"{clean_body}\n"
    )
    skill_file = target_dir / "SKILL.md"
    if skill_file.exists() and _is_symlink_or_reparse(skill_file):
        raise ValueError("目标 SKILL.md 为符号链接，拒绝写入")
    skill_file.write_text(content, encoding="utf-8")
    summary = _inspect_skill_dir(target_dir, _load_disabled_ids(base_dir))
    if summary is None:
        raise ValueError("保存后的 SKILL.md 校验未通过")
    return summary


def remove_skill(skill_id: str, base_dir: Path | None = None) -> bool:
    folder_id = _validate_skill_id(skill_id)
    target_dir = skills_dir(base_dir) / folder_id
    if not target_dir.exists():
        return False
    if _is_symlink_or_reparse(target_dir):
        raise ValueError("拒绝删除符号链接目录")
    shutil.rmtree(target_dir)
    disabled = _load_disabled_ids(base_dir)
    if folder_id in disabled:
        disabled.discard(folder_id)
        _save_disabled_ids(disabled, base_dir)
    return True


def _safe_rel_parts(rel_posix: str) -> tuple[str, ...] | None:
    parts = PurePosixPath(rel_posix).parts
    if not parts:
        return None
    for part in parts:
        if part in ("", ".", "..") or ":" in part or "\\" in part:
            return None
        if part.casefold() in EXCLUDED_DIRECTORIES or part.startswith(".env"):
            return None
    if sensitive_path(rel_posix):
        return None
    return parts


def import_skill_archive(zip_path: Path, base_dir: Path | None = None) -> list[SkillSummary]:
    """Import one or more `SKILL.md` skills from a `.zip` archive."""
    if not zipfile.is_zipfile(zip_path):
        raise ValueError("上传的文件不是有效的 ZIP 压缩包")
    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = [info for info in zf.infolist() if not info.is_dir()]
        if not infos:
            raise ValueError("压缩包为空")
        if len(infos) > MAX_ARCHIVE_FILES:
            raise ValueError(f"压缩包内文件过多（最多支持 {MAX_ARCHIVE_FILES} 个文件）")
        total_bytes = sum(max(0, info.file_size) for info in infos)
        if total_bytes > MAX_UNCOMPRESSED_BYTES:
            raise ValueError("压缩包解压后体积超过 32 MB 上限")

        # Locate all SKILL.md entries inside the archive
        skill_roots: list[tuple[tuple[str, ...], str]] = []
        for info in infos:
            # Reject Unix symlinks in zip external_attr
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError("压缩包内包含符号链接，已拒绝导入")
            parts = _safe_rel_parts(info.filename.replace("\\", "/"))
            if not parts:
                continue
            if parts[-1] == "SKILL.md":
                prefix = parts[:-1]
                raw_text = zf.read(info).decode("utf-8", errors="strict")
                vals, _ = _parse_frontmatter(raw_text)
                candidate_id = vals.get("name") or (prefix[-1] if prefix else zip_path.stem)
                folder_id = _validate_skill_id(candidate_id)
                skill_roots.append((prefix, folder_id))

        if not skill_roots:
            raise ValueError("压缩包中未找到符合规范的 SKILL.md（需包含 YAML frontmatter 的 name 与 description）")

        root = skills_dir(base_dir)
        root.mkdir(parents=True, exist_ok=True)
        disabled = _load_disabled_ids(base_dir)
        imported: list[SkillSummary] = []

        for prefix, folder_id in skill_roots:
            dest_dir = root / folder_id
            if dest_dir.exists():
                if _is_symlink_or_reparse(dest_dir):
                    raise ValueError(f"目标目录异常：{folder_id}")
                shutil.rmtree(dest_dir)
            dest_dir.mkdir(parents=True, exist_ok=True)

            for info in infos:
                parts = _safe_rel_parts(info.filename.replace("\\", "/"))
                if not parts or len(parts) <= len(prefix):
                    continue
                if parts[: len(prefix)] != prefix:
                    continue
                rel = parts[len(prefix) :]
                out_file = dest_dir.joinpath(*rel)
                out_file.parent.mkdir(parents=True, exist_ok=True)
                out_file.write_bytes(zf.read(info))

            summary = _inspect_skill_dir(dest_dir, disabled)
            if summary is None:
                shutil.rmtree(dest_dir, ignore_errors=True)
                raise ValueError(f"技能「{folder_id}」缺少有效的 name 或 description，导入已回滚")
            imported.append(summary)

    return imported


def import_skill_folder(source_path: Path, base_dir: Path | None = None) -> list[SkillSummary]:
    """Import one skill directory (or a parent folder of skill directories) from local disk."""
    src = Path(source_path).expanduser()
    if not src.exists() or not src.is_dir() or _is_symlink_or_reparse(src):
        raise ValueError("所选路径不是有效的本地文件夹")

    candidates: list[Path] = []
    if (src / "SKILL.md").is_file():
        candidates.append(src)
    else:
        for child in sorted(src.iterdir()):
            if child.is_dir() and not _is_symlink_or_reparse(child) and (child / "SKILL.md").is_file():
                candidates.append(child)
    if not candidates:
        raise ValueError("该文件夹下未找到 SKILL.md 文件")

    root = skills_dir(base_dir)
    root.mkdir(parents=True, exist_ok=True)
    disabled = _load_disabled_ids(base_dir)
    imported: list[SkillSummary] = []

    for candidate in candidates:
        raw_text = (candidate / "SKILL.md").read_text("utf-8")
        vals, _ = _parse_frontmatter(raw_text)
        folder_id = _validate_skill_id(vals.get("name") or candidate.name)
        dest_dir = root / folder_id
        if candidate.resolve() == dest_dir.resolve():
            summary = _inspect_skill_dir(dest_dir, disabled)
            if summary:
                imported.append(summary)
            continue
        if dest_dir.exists():
            if _is_symlink_or_reparse(dest_dir):
                raise ValueError(f"目标目录异常：{folder_id}")
            shutil.rmtree(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)

        file_count = 0
        for item in candidate.rglob("*"):
            if _is_symlink_or_reparse(item) or not item.is_file():
                continue
            rel = item.relative_to(candidate).as_posix()
            parts = _safe_rel_parts(rel)
            if not parts:
                continue
            file_count += 1
            if file_count > MAX_ARCHIVE_FILES:
                shutil.rmtree(dest_dir, ignore_errors=True)
                raise ValueError(f"技能目录文件过多（超过 {MAX_ARCHIVE_FILES} 个文件）")
            out_file = dest_dir.joinpath(*parts)
            out_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, out_file)

        summary = _inspect_skill_dir(dest_dir, disabled)
        if summary is None:
            shutil.rmtree(dest_dir, ignore_errors=True)
            raise ValueError(f"技能「{folder_id}」的 SKILL.md 缺少有效的 name 或 description")
        imported.append(summary)

    return imported


_SKILL_STOP_BIGRAMS = frozenset({
    "用户", "使用", "启用", "技能", "时候", "要求", "进行", "通过",
    "相关", "处理", "内容", "用于", "适合", "需要", "自动", "当前",
    "本技", "支持", "或者", "以及", "包含", "提供", "根据", "完成",
})


def _score(skill: Skill, user_message: str) -> int:
    """Lexical overlap between skill description/name and user message (ASCII + CJK bigrams)."""
    from personai.common.tokenize import tokenize

    message = str(user_message or "").casefold()
    if not message.strip():
        return 0
    score = 0
    name_low = skill.name.casefold()
    if name_low and name_low in message:
        score += 4
    msg_terms = set(tokenize(message, for_query=True))
    if not msg_terms:
        return score
    desc_terms = set(tokenize(skill.description, for_query=True))
    name_terms = set(tokenize(skill.name, for_query=True))
    for term in (desc_terms | name_terms) & msg_terms:
        if term in _SKILL_STOP_BIGRAMS:
            continue
        # ASCII keywords (e.g. pdf, git, bilibili) carry higher precision than a CJK bigram.
        score += 2 if term.isascii() else 1
    return score


def build_skills_index_section(user_message: str, base_dir: Path | None = None) -> str:
    """Render compact skill index pointing the model to on-demand `read_file`."""
    skills = load_skills(base_dir)
    if not skills:
        return ""
    scored = [(s, _score(s, user_message)) for s in skills]
    hits = [(s, sc) for s, sc in scored if sc > 0]
    hits.sort(key=lambda pair: (-pair[1], pair[0].name))
    top_skills = [s for s, _ in hits[:MAX_LISTED_SKILLS]]
    if not top_skills:
        return ""
    lines = [
        "[可用技能] 下列技能可能与本轮任务相关。需要时用 read_file 读取对应"
        "SKILL.md 按其步骤执行；不相关就忽略，不要为了用而用。",
    ]
    for skill in top_skills:
        lines.append(f"- {skill.name}：{skill.description}（{skill.path}）")
    return "\n".join(lines)
