"""本地知识包（Pack）加载、匹配与提示词注入。

这是「通用底座」的一部分，**完全不认识任何具体领域**（Unity / 写作 / 前端……）。
领域能力全部以 pack 形式存在于 `.personai/packs/<id>/` 下：

    .personai/packs/<id>/
        pack.json          # 清单：id / name / description / keywords / enabled
        knowledge/*.md     # 领域资料、事实
        skills/*.md        # 处理某类任务的步骤与判断

对话时按用户消息做关键词打分，选出最相关的若干 pack，把其中的
knowledge / skill 作为「用户提供的工作上下文」注入系统提示词。

移植自 Electron 原型的 lib/pack-loader.ts，逻辑与语言无关。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from personai.config import atomic_write_json, get_personai_dir

from personai.common.log import get_logger

_log = get_logger("pack_loader")

MAX_PACKS = 3
MAX_DOCS_PER_SECTION = 4
MAX_DOC_CHARS = 2200

_SPLIT_RE = re.compile(r"[\s,，/\\|:：;；._-]+")


@dataclass
class PackDocument:
    title: str
    relative_path: str
    content: str


@dataclass
class LoadedPack:
    id: str
    name: str
    description: str
    version: str
    enabled: bool
    keywords: list[str]
    root_dir: str
    knowledge: list[PackDocument] = field(default_factory=list)
    skills: list[PackDocument] = field(default_factory=list)


@dataclass
class PackSummary:
    id: str
    name: str
    description: str
    version: str
    enabled: bool
    keywords: list[str]
    directory: str
    knowledge_count: int
    skill_count: int


@dataclass
class _ManifestEntry:
    directory: str
    root_dir: Path
    manifest_path: Path
    manifest: dict


def _packs_dir(base_dir: Optional[Path] = None) -> Path:
    """packs 根目录。默认 `.personai/packs`；测试可传入覆盖。"""
    if base_dir is not None:
        return Path(base_dir)
    return get_personai_dir() / "packs"


def _normalize(value: str) -> str:
    return value.lower().strip()


def _to_str_list(value) -> list[str]:
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str)]
    return []


def _read_title(file_name: str, content: str) -> str:
    m = re.search(r"^#\s+(.+)$", content, re.MULTILINE)
    if m:
        return m.group(1).strip()
    return Path(file_name).stem


def _read_markdown_docs(section_dir: Path, pack_root: Path) -> list[PackDocument]:
    if not section_dir.is_dir():
        return []
    docs: list[PackDocument] = []
    for entry in section_dir.iterdir():
        if not entry.is_file() or entry.suffix.lower() != ".md":
            continue
        try:
            content = entry.read_text("utf-8")
        except OSError as e:
            _log.warning(f"读取失败 {entry}: {e}")
            continue
        rel = entry.relative_to(pack_root).as_posix()
        docs.append(PackDocument(_read_title(entry.name, content), rel, content))
    docs.sort(key=lambda d: d.relative_path)
    return docs


def _read_manifest_entries(base_dir: Optional[Path] = None) -> list[_ManifestEntry]:
    packs_dir = _packs_dir(base_dir)
    if not packs_dir.is_dir():
        return []
    entries: list[_ManifestEntry] = []
    for entry in packs_dir.iterdir():
        if not entry.is_dir():
            continue
        manifest_path = entry / "pack.json"
        if not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text("utf-8"))
            if not isinstance(manifest, dict):
                continue
        except (OSError, json.JSONDecodeError) as e:
            _log.warning(f"清单解析失败 {manifest_path}: {e}")
            continue
        entries.append(_ManifestEntry(entry.name, entry, manifest_path, manifest))
    entries.sort(key=lambda e: e.directory)
    return entries


def _manifest_keywords(manifest: dict, pack_id: str, name: str) -> list[str]:
    raw = [pack_id, name, *_to_str_list(manifest.get("keywords"))]
    seen: dict[str, None] = {}
    for term in raw:
        n = _normalize(term)
        if n:
            seen.setdefault(n, None)
    return list(seen.keys())


def load_packs(
    base_dir: Optional[Path] = None, *, include_disabled: bool = False
) -> list[LoadedPack]:
    """加载全部 pack（含 knowledge/skill 文档）。默认跳过 enabled=false。"""
    packs: list[LoadedPack] = []
    for entry in _read_manifest_entries(base_dir):
        m = entry.manifest
        if m.get("enabled") is False and not include_disabled:
            continue
        pack_id = (m.get("id") or "").strip() or entry.directory
        name = (m.get("name") or "").strip() or pack_id
        description = (m.get("description") or "").strip()
        version = (m.get("version") or "").strip()
        enabled = m.get("enabled") is not False
        keywords = _manifest_keywords(m, pack_id, name)
        knowledge = _read_markdown_docs(entry.root_dir / "knowledge", entry.root_dir)
        skills = _read_markdown_docs(entry.root_dir / "skills", entry.root_dir)
        packs.append(
            LoadedPack(
                id=pack_id,
                name=name,
                description=description,
                version=version,
                enabled=enabled,
                keywords=keywords,
                root_dir=str(entry.root_dir),
                knowledge=knowledge,
                skills=skills,
            )
        )
    packs.sort(key=lambda p: p.name)
    return packs


def list_pack_summaries(base_dir: Optional[Path] = None) -> list[PackSummary]:
    """列出所有 pack 概要（含禁用），供设置页展示。"""
    summaries: list[PackSummary] = []
    for entry in _read_manifest_entries(base_dir):
        m = entry.manifest
        pack_id = (m.get("id") or "").strip() or entry.directory
        name = (m.get("name") or "").strip() or pack_id
        keywords = _manifest_keywords(m, pack_id, name)
        knowledge = _read_markdown_docs(entry.root_dir / "knowledge", entry.root_dir)
        skills = _read_markdown_docs(entry.root_dir / "skills", entry.root_dir)
        summaries.append(
            PackSummary(
                id=pack_id,
                name=name,
                description=(m.get("description") or "").strip(),
                version=(m.get("version") or "").strip(),
                enabled=m.get("enabled") is not False,
                keywords=keywords,
                directory=entry.directory,
                knowledge_count=len(knowledge),
                skill_count=len(skills),
            )
        )
    summaries.sort(key=lambda s: s.name)
    return summaries


def set_pack_enabled(
    pack_id: str, enabled: bool, base_dir: Optional[Path] = None
) -> PackSummary:
    """启用/停用某个 pack（写回 pack.json 的 enabled）。"""
    normalized = pack_id.strip()
    if not normalized:
        raise ValueError("pack_id is required.")
    entries = _read_manifest_entries(base_dir)
    target = None
    for item in entries:
        pid = (item.manifest.get("id") or "").strip() or item.directory
        if pid == normalized or item.directory == normalized:
            target = item
            break
    if target is None:
        raise ValueError(f"Pack not found: {normalized}")
    next_manifest = {**target.manifest, "enabled": enabled}
    # 原子性写回：pack.json 是用户手工维护的文件，写坏了整个 pack 报废
    atomic_write_json(target.manifest_path, next_manifest, trailing_newline=True)
    updated_id = (next_manifest.get("id") or "").strip() or target.directory
    for summary in list_pack_summaries(base_dir):
        if summary.id == updated_id:
            return summary
    raise ValueError(f"Pack not found after update: {normalized}")


def _score_pack(pack: LoadedPack, user_message: str) -> int:
    query = _normalize(user_message)
    if not query:
        return 0
    score = 0
    searchable = [
        pack.id,
        pack.name,
        pack.description,
        *pack.keywords,
        *[d.title for d in pack.knowledge],
        *[d.title for d in pack.skills],
    ]
    for term in (_normalize(t) for t in searchable):
        if not term:
            continue
        if term in query:
            score += 5
        for part in _SPLIT_RE.split(term):
            if len(part) >= 2 and part in query:
                score += 1
    return score


def select_relevant_packs(
    packs: list[LoadedPack], user_message: str, max_packs: int = MAX_PACKS
) -> list[LoadedPack]:
    """按关键词打分选出与本轮消息最相关的 pack（score>0，取前 max_packs）。"""
    scored = [(p, _score_pack(p, user_message)) for p in packs]
    scored = [pair for pair in scored if pair[1] > 0]
    scored.sort(key=lambda pair: (-pair[1], pair[0].name))
    return [p for p, _ in scored[:max_packs]]


def _truncate_doc(content: str) -> str:
    trimmed = content.strip()
    if len(trimmed) <= MAX_DOC_CHARS:
        return trimmed
    return trimmed[:MAX_DOC_CHARS].strip() + "\n..."


_CJK_BLOCK_RE = re.compile(r"[一-鿿]{2,}")
_DOC_SCORE_HEAD_CHARS = 600


def _score_doc(doc: PackDocument, query: str) -> int:
    """单篇文档与本轮消息的相关度：标题重、正文前缀轻。query 已 normalize。"""
    if not query:
        return 0
    score = 0
    title = _normalize(doc.title)
    if title and title in query:
        score += 6
    for part in _SPLIT_RE.split(title):
        if len(part) >= 2 and part in query:
            score += 2
    body = _normalize(doc.content[:_DOC_SCORE_HEAD_CHARS])
    for part in _SPLIT_RE.split(query):
        if len(part) >= 2 and part in body:
            score += 1
    for block in _CJK_BLOCK_RE.findall(query):
        if block in body or block in title:
            score += 2
        elif len(block) >= 4:
            for i in range(0, len(block) - 1, 2):
                if block[i : i + 2] in body:
                    score += 1
    return score


def _select_docs(docs: list[PackDocument], user_message: str) -> list[PackDocument]:
    """按本轮消息给包内文档排序再截前 N 篇。

    原先按文件名顺序取前 N 篇：包里一旦超过 N 篇，靠后的永远注入不到。
    现在有命中的按分数排前，没命中的按原顺序补位（包被选中说明主题相关，
    通用文档仍值得带上），总数不变。
    """
    if len(docs) <= MAX_DOCS_PER_SECTION:
        return docs
    query = _normalize(user_message)
    scored = sorted(
        enumerate(docs),
        key=lambda p: (-_score_doc(p[1], query), p[0]),
    )
    return [d for _, d in scored[:MAX_DOCS_PER_SECTION]]


def _format_docs(label: str, docs: list[PackDocument], user_message: str = "") -> str:
    if not docs:
        return ""
    blocks = [
        f"### {d.title}\nSource: {d.relative_path}\n{_truncate_doc(d.content)}"
        for d in _select_docs(docs, user_message)
    ]
    return f"\n{label}:\n" + "\n\n".join(blocks)


def format_packs_for_prompt(packs: list[LoadedPack], user_message: str = "") -> str:
    """把选中的 pack 渲染成可注入系统提示词的文本段。无 pack 时返回空串。

    user_message 用于包内文档排序；不传则按文件名顺序（旧行为）。
    """
    if not packs:
        return ""
    blocks = []
    for pack in packs:
        parts = [
            f"## {pack.name}",
            f"Description: {pack.description}" if pack.description else "",
            f"Keywords: {', '.join(pack.keywords)}" if pack.keywords else "",
            _format_docs("Knowledge", pack.knowledge, user_message),
            _format_docs("Skills", pack.skills, user_message),
        ]
        blocks.append("\n".join(p for p in parts if p))
    return "\n".join(
        [
            "Relevant local knowledge packs and skills:",
            "Use these as user-provided working context. Skills describe how to "
            "approach a task; knowledge describes domain facts. Do not claim you "
            "executed a skill unless a tool was actually run.",
            "\n\n".join(blocks),
        ]
    )


def load_plugin_packs(plugin_manager=None) -> list[LoadedPack]:
    """从已启用的第三方插件包中加载内嵌的 Skill 文档（ADR 0029 M3）。

    只有当前处于 enabled=True 状态的插件才会参与提示词注入；停用或卸载后自动下线。
    """
    from .package import MAX_SKILL_BYTES, MAX_SKILL_FILES, PluginError, reject_link, safe_relative

    try:
        if plugin_manager is None:
            from .manager import get_plugin_manager
            plugin_manager = get_plugin_manager()
        records = plugin_manager.list_plugins()
    except (PluginError, OSError) as exc:
        _log.warning("读取插件 Skill 列表失败，已跳过：%s", exc)
        return []

    packs: list[LoadedPack] = []
    for record in records:
        if not record.get("enabled"):
            continue
        skill_files = record.get("skillFiles") or []
        if not skill_files:
            continue
        pid = str(record.get("id") or "")
        manifest = record.get("manifest") or {}
        if record.get("devLink"):
            pkg_root = Path(str(record.get("devPath") or ""))
        else:
            pkg_root = Path(plugin_manager.root) / "packages" / pid
        try:
            if not pkg_root.is_dir():
                continue
            reject_link(pkg_root)
            resolved_root = pkg_root.resolve()
        except (PluginError, OSError):
            continue

        docs: list[PackDocument] = []
        for raw_rel in skill_files[:MAX_SKILL_FILES]:
            try:
                rel = safe_relative(str(raw_rel))
                target = pkg_root / rel
                if not target.is_file():
                    continue
                reject_link(target)
                if not target.resolve().is_relative_to(resolved_root):
                    continue
                if target.stat().st_size > MAX_SKILL_BYTES:
                    continue
                content = target.read_text("utf-8")
            except (PluginError, OSError, UnicodeError):
                continue
            docs.append(PackDocument(_read_title(target.name, content), f"plugin:{pid}/{rel}", content))
        if not docs:
            continue

        skills_meta = manifest.get("skills") if isinstance(manifest.get("skills"), dict) else {}
        tool_names = [str(t.get("name") or "") for t in (record.get("tools") or []) if isinstance(t, dict)]
        raw_keywords = [
            pid,
            str(manifest.get("name") or pid),
            *_to_str_list(skills_meta.get("keywords")),
            *tool_names,
        ]
        seen_kw: dict[str, None] = {}
        for term in raw_keywords:
            n = _normalize(term)
            if n:
                seen_kw.setdefault(n, None)
        packs.append(
            LoadedPack(
                id=f"plugin:{pid}",
                name=f"{manifest.get('name') or pid}（插件技能）",
                description=str(manifest.get("description") or "").strip(),
                version=str(manifest.get("version") or "").strip(),
                enabled=True,
                keywords=list(seen_kw.keys()),
                root_dir=str(pkg_root),
                knowledge=[],
                skills=docs,
            )
        )
    packs.sort(key=lambda p: p.name)
    return packs


def build_relevant_pack_prompt(
    user_message: str,
    base_dir: Optional[Path] = None,
    *,
    plugin_manager=None,
    include_plugins: Optional[bool] = None,
) -> str:
    """一步到位：加载（本地知识包 + 已启用插件 Skill）→ 选相关 → 渲染。供对话链路直接调用。"""
    packs = load_packs(base_dir)
    should_include = ((base_dir is None) or (plugin_manager is not None)) if include_plugins is None else include_plugins
    if should_include:
        packs = [*packs, *load_plugin_packs(plugin_manager)]
    relevant = select_relevant_packs(packs, user_message)
    return format_packs_for_prompt(relevant, user_message)
