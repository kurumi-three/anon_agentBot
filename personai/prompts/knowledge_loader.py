"""用户本地 knowledge/ 目录：加载、关键词打分、注入 system 提示词。

与标准技能（`.personai/skills/<id>/SKILL.md`）的分工：
  - `knowledge/` 放「是什么」——用户自己的背景笔记、项目约定与 GitHub 项目精读笔记
    （`knowledge/learned/`，同时兼容历史留存笔记），命中后直接摘录背景片段；
  - `.personai/skills/` 放「怎么做」——可复用的方法论/工作流/SOP（含 `learn_skill`
    自学的技能），只在提示词放一行索引，由模型按需 `read_file` 读取正文。

目录约定（可递归）：
  knowledge/
    assistant/*.md
    project-notes/*.md
    learned/*.md
    ...

缺失目录或空消息 → 返回空串，绝不抛到对话链路。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from personai.config import get_app_root
from personai.common.log import get_logger

_log = get_logger("knowledge_loader")

MAX_DOCS = 4
# 注入门槛：1 分只是「查询里某个词在正文出现过一次」，几乎不相关（一句
# 「帮我看看这个项目」就能让全部笔记拿到 1 分整段注入）。
# 2 分 = 一个完整中文主题词命中，或两个英文词命中——这才是「真的在问
# 这个主题」。门槛定 2：拦掉磁磁碰碰的 1 分，保住主题命中。
MIN_RELEVANCE_SCORE = 2
MAX_DOC_CHARS = 1800
# 正文前缀参与打分，避免整文件扫描开销
SCORE_BODY_CHARS = 800

_SPLIT_RE = re.compile(r"[\s,，/\\|:：;；._\-]+")
_HEADING_RE = re.compile(r"^#{1,6}\s+(.+)$", re.MULTILINE)


@dataclass
class KnowledgeDoc:
    title: str
    relative_path: str
    content: str
    headings: str = ""  # 全文各级标题拼接，打分用：长文的主题词多在标题里

    def __post_init__(self) -> None:
        if not self.headings:
            self.headings = " ".join(m.group(1).strip() for m in _HEADING_RE.finditer(self.content))


def _knowledge_root(base_dir: Optional[Path] = None) -> Path:
    if base_dir is not None:
        return Path(base_dir)
    return get_app_root() / "knowledge"


def _read_title(file_name: str, content: str) -> str:
    m = re.search(r"^#\s+(.+)$", content, re.MULTILINE)
    if m:
        return m.group(1).strip()
    return Path(file_name).stem


# 缓存:每轮对话都会调 load_knowledge_docs,原先每次重读全部文件。
# 按 (相对路径, mtime, size) 签名判断是否变过,没变直接复用。
_Signature = tuple[tuple[str, int, int], ...]
_cache: dict[str, tuple[_Signature, list[KnowledgeDoc]]] = {}


def invalidate_cache() -> None:
    _cache.clear()


def load_knowledge_docs(base_dir: Optional[Path] = None) -> list[KnowledgeDoc]:
    """递归加载 knowledge 下全部 .md。目录不存在返回 []。签名未变时返回缓存。"""
    root = _knowledge_root(base_dir)
    if not root.is_dir():
        return []
    try:
        paths = [p for p in sorted(root.rglob("*.md")) if p.is_file()]
        sig: _Signature = tuple(
            (p.relative_to(root).as_posix(), p.stat().st_mtime_ns, p.stat().st_size)
            for p in paths
        )
    except OSError as e:
        _log.warning(f"扫描 knowledge 失败: {e}")
        return []
    key = str(root.resolve())
    cached = _cache.get(key)
    if cached is not None and cached[0] == sig:
        return cached[1]

    docs: list[KnowledgeDoc] = []
    for path in paths:
        try:
            content = path.read_text("utf-8")
        except OSError as e:
            _log.warning(f"读取失败 {path}: {e}")
            continue
        try:
            rel = path.relative_to(root).as_posix()
        except ValueError:
            rel = path.name
        docs.append(KnowledgeDoc(_read_title(path.name, content), rel, content))
    _cache[key] = (sig, docs)
    return docs


def _normalize(value: str) -> str:
    return value.lower().strip()


def _score_doc(doc: KnowledgeDoc, user_message: str) -> int:
    query = _normalize(user_message)
    if not query:
        return 0
    score = 0
    # 路径段、标题权重大于正文
    path_parts = [p for p in re.split(r"[/\\._\-]+", doc.relative_path) if p]
    searchable_heavy = [_normalize(doc.title), *(_normalize(p) for p in path_parts)]
    for term in searchable_heavy:
        if not term:
            continue
        if term in query:
            score += 6
        for part in _SPLIT_RE.split(term):
            if len(part) >= 2 and part in query:
                score += 2
    # 正文前缀 + 全文标题:长文的主题词多在后面的小标题里,只看前 800 字会漏
    body = _normalize(doc.content[:SCORE_BODY_CHARS] + "\n" + doc.headings)
    # 从查询抽 token：英文词 + 连续中文 2-grams 太贵，改用「查询分词在正文」
    for part in _SPLIT_RE.split(query):
        if len(part) >= 2 and part in body:
            score += 1
    # 中文：查询里长度≥2 的子串（简化：连续 CJK 块）
    for block in re.findall(r"[一-龥]{2,}", query):
        if block in body:
            score += 2
        elif len(block) >= 4:
            # 长句取 2 字滑窗
            for i in range(0, len(block) - 1, 2):
                bi = block[i : i + 2]
                if bi in body:
                    score += 1
    return score


def select_relevant_docs(
    docs: list[KnowledgeDoc],
    user_message: str,
    *,
    max_docs: int = MAX_DOCS,
    min_score: int = MIN_RELEVANCE_SCORE,
) -> list[KnowledgeDoc]:
    """按相关分选文档；低于门槛的不注入。

    门槛的必要性：评分体系里 score=1 只意味着「查询里某个词在正文里出现过
    一次」——一句「帮我看看这个项目」就能让全部笔记拿到 1 分并整段注入，
    每轮白送几千 token 且与问题无关。2 分（完整主题词命中）才值得进。
    """
    scored = [(d, _score_doc(d, user_message)) for d in docs]
    scored = [p for p in scored if p[1] >= max(1, min_score)]
    scored.sort(key=lambda p: (-p[1], p[0].relative_path))
    return [d for d, _ in scored[:max_docs]]


def _truncate(content: str) -> str:
    trimmed = content.strip()
    if len(trimmed) <= MAX_DOC_CHARS:
        return trimmed
    return trimmed[:MAX_DOC_CHARS].rstrip() + "\n..."


def format_docs_for_prompt(docs: list[KnowledgeDoc]) -> str:
    if not docs:
        return ""
    blocks = [
        f"### {d.title}\n来源: knowledge/{d.relative_path}\n{_truncate(d.content)}"
        for d in docs
    ]
    return "\n".join(
        [
            "[用户本地知识库]（来自仓库 knowledge/ 目录的笔记与项目约定；"
            "仅作背景参考，勿编造其中未写明的事实）",
            "\n\n".join(blocks),
        ]
    )


def build_relevant_knowledge_prompt(
    user_message: str,
    base_dir: Optional[Path] = None,
) -> str:
    """加载 → 打分 → 渲染。无命中 / 目录空 → 空串。"""
    docs = load_knowledge_docs(base_dir)
    if not docs:
        return ""
    relevant = select_relevant_docs(docs, user_message)
    return format_docs_for_prompt(relevant)
