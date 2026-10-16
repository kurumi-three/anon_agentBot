"""study/ 学习资料的离线检索：分块 + BM25 打分，纯标准库。

为什么不用 search_workspace：
  它是单个子串逐行匹配、不排序、取前 N 条。教材里「函数」这种词一搜，
  前 20 条全来自按字母序排最前的那个文件，后面章节永远轮不到；换个说法
  或者概念在教材里叫别的名字就查不到。

这里做的事：
  1. 把 study/ 下每篇 .md 按段落切成 ~600 字的块，记住起始行号（read_file 可续读）
     和来源行（`> 来源：xxx.pdf · 第 a-b 页`，ingest 写的）；
  2. 查询按「ASCII 词 + 中文二字滑窗」分词，对每块算 BM25；
  3. 结果按分数排序，带路径、行号、来源。

不引向量库（见 docs/conversation-habits.md 的既定立场）。二字滑窗对中文
的召回足够用，之后要上 embedding 只需换打分器，分块与缓存都能复用。

缓存：按 (相对路径, mtime, size) 签名判断 study/ 是否变过，没变就复用
内存里的块；变了整体重建。几百篇教材重建是几十毫秒级，不做增量。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from personai.common.log import get_logger

_log = get_logger("study_index")

# 单块目标长度与硬上限。块太大命中片段就啰嗦，太小上下文又不够。
CHUNK_TARGET_CHARS = 600
CHUNK_HARD_CHARS = 1200

BM25_K1 = 1.5
BM25_B = 0.75
# 标题/来源行里的命中按这个倍数记 tf——标题命中比正文里顺带提到更有分量
TITLE_TF_WEIGHT = 2

_ASCII_RE = re.compile(r"[a-z0-9][a-z0-9+#.\-]*")
_CJK_RE = re.compile(r"[一-鿿]+")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?；;\n])")

# 问句里到处都有、不携带主题信息的二字片段，只从查询里剔除（文档侧保留）
_QUERY_STOP_BIGRAMS = frozenset(
    {
        "什么", "怎么", "怎样", "如何", "为什", "么是", "是什", "哪些", "哪个",
        "可以", "能不", "不能", "请问", "帮我", "一下", "这个", "那个", "的话",
        "有没", "没有", "是不", "不是", "还是", "或者", "以及", "关于", "对于",
        "告诉", "解释", "讲讲", "说说", "看看", "查查", "找找", "一个", "一道",
        "这道", "那道", "题目", "问题",
    }
)


@dataclass
class StudyChunk:
    relative_path: str  # 相对 study 根的 posix 路径
    title: str
    meta: str  # 来源行（去掉引用符号），可能为空
    start_line: int  # 1-based，块正文第一行在文件里的行号
    text: str
    _lower: str = ""
    _title_lower: str = ""

    def __post_init__(self) -> None:
        self._lower = self.text.lower()
        self._title_lower = f"{self.title} {self.meta}".lower()


def tokenize(text: str, *, for_query: bool = False) -> list[str]:
    """ASCII 词（≥2 字符或纯数字）+ 中文二字滑窗；单个汉字块保留原字。"""
    lowered = str(text or "").lower()
    tokens: list[str] = []
    for m in _ASCII_RE.finditer(lowered):
        word = m.group().strip(".-")
        if len(word) >= 2 or word.isdigit():
            tokens.append(word)
    for block in _CJK_RE.findall(lowered):
        if len(block) == 1:
            tokens.append(block)
            continue
        for i in range(len(block) - 1):
            bigram = block[i : i + 2]
            if for_query and bigram in _QUERY_STOP_BIGRAMS:
                continue
            tokens.append(bigram)
    if for_query:
        seen: dict[str, None] = {}
        for t in tokens:
            seen.setdefault(t, None)
        return list(seen)
    return tokens


# ── 分块 ──


def _split_long_paragraph(text: str, limit: int) -> list[str]:
    """超长段落按句号/换行切，仍超长就硬切。"""
    pieces: list[str] = []
    buf = ""
    for sentence in _SENTENCE_SPLIT_RE.split(text):
        if not sentence:
            continue
        if len(buf) + len(sentence) > limit and buf:
            pieces.append(buf)
            buf = ""
        while len(sentence) > limit:
            pieces.append(sentence[:limit])
            sentence = sentence[limit:]
        buf += sentence
    if buf:
        pieces.append(buf)
    return pieces


def chunk_document(
    content: str,
    *,
    target: int = CHUNK_TARGET_CHARS,
    hard: int = CHUNK_HARD_CHARS,
) -> tuple[str, str, list[tuple[int, str]]]:
    """返回 (标题, 来源行, [(起始行号, 正文)])。

    标题取第一个 `# ` 行，来源行取标题后的第一个 `> ` 引用行——两者不进块
    正文，作为每块的附加信息参与打分。段落按空行分，累积到 target 就切；
    单段超过 hard 再按句子切。
    """
    lines = content.splitlines()
    title = ""
    meta = ""
    body_start = 0
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if not title and stripped.startswith("#"):
            title = stripped.lstrip("#").strip()
            body_start = idx + 1
            continue
        if title and not meta and stripped.startswith(">"):
            meta = stripped.lstrip(">").strip()
            body_start = idx + 1
            continue
        break

    # 段落 = 连续非空行；记住每段起始行号（1-based）
    paragraphs: list[tuple[int, str]] = []
    buf: list[str] = []
    buf_start = 0
    for idx in range(body_start, len(lines)):
        line = lines[idx]
        if line.strip():
            if not buf:
                buf_start = idx + 1
            buf.append(line.rstrip())
        elif buf:
            paragraphs.append((buf_start, "\n".join(buf)))
            buf = []
    if buf:
        paragraphs.append((buf_start, "\n".join(buf)))

    chunks: list[tuple[int, str]] = []
    cur: list[str] = []
    cur_start = 0
    cur_len = 0
    for start, para in paragraphs:
        # 小标题另起一块:一节的内容和它的标题待在一起,查询才会落到答案所在的节,
        # 而不是落到只含标题的上一块尾巴
        is_heading = para.lstrip().startswith("#")
        parts = [para] if len(para) <= hard else _split_long_paragraph(para, hard)
        for part in parts:
            if cur and (is_heading or cur_len + len(part) > target):
                chunks.append((cur_start, "\n\n".join(cur)))
                cur, cur_len = [], 0
            if not cur:
                cur_start = start
            cur.append(part)
            cur_len += len(part)
            is_heading = False
    if cur:
        chunks.append((cur_start, "\n\n".join(cur)))
    return title, meta, chunks


# ── 加载与缓存 ──

_Signature = tuple[tuple[str, int, int], ...]
_cache: dict[str, tuple[_Signature, list[StudyChunk]]] = {}


def _signature(root: Path) -> tuple[_Signature, list[Path]]:
    entries: list[tuple[str, int, int]] = []
    paths: list[Path] = []
    for path in sorted(root.rglob("*.md")):
        if not path.is_file():
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        rel = path.relative_to(root).as_posix()
        entries.append((rel, st.st_mtime_ns, st.st_size))
        paths.append(path)
    return tuple(entries), paths


def load_chunks(root: Path) -> list[StudyChunk]:
    """加载 study 根下全部 .md 并分块；签名没变直接返回缓存。目录不存在 → []。"""
    root = Path(root)
    if not root.is_dir():
        return []
    try:
        sig, paths = _signature(root)
    except OSError as exc:
        _log.warning(f"扫描 study 失败: {exc}")
        return []
    key = str(root.resolve())
    cached = _cache.get(key)
    if cached is not None and cached[0] == sig:
        return cached[1]

    chunks: list[StudyChunk] = []
    for path in paths:
        try:
            content = path.read_text("utf-8", errors="replace")
        except OSError as exc:
            _log.warning(f"读取失败 {path}: {exc}")
            continue
        rel = path.relative_to(root).as_posix()
        title, meta, pieces = chunk_document(content)
        if not title:
            title = path.stem
        for start_line, text in pieces:
            chunks.append(StudyChunk(rel, title, meta, start_line, text))
    _cache[key] = (sig, chunks)
    _log.info(f"study 索引重建: {len(paths)} 篇 / {len(chunks)} 块")
    return chunks


def invalidate_cache() -> None:
    _cache.clear()


# ── 检索 ──


@dataclass
class StudyHit:
    chunk: StudyChunk
    score: float


def search(
    query: str,
    *,
    root: Path,
    subject: str = "",
    limit: int = 5,
) -> list[StudyHit]:
    """BM25 检索。subject 非空时只看相对路径含该子串的块（大小写不敏感）。"""
    terms = tokenize(query, for_query=True)
    if not terms:
        return []
    chunks = load_chunks(root)
    if subject:
        needle = subject.lower()
        chunks = [c for c in chunks if needle in c.relative_path.lower()]
    if not chunks:
        return []

    n = len(chunks)
    avgdl = sum(len(c.text) for c in chunks) / n or 1.0
    # df 在查询时按需算：查询词只有几个，扫一遍块是毫秒级，不必落盘倒排表
    idf: dict[str, float] = {}
    for term in terms:
        df = sum(1 for c in chunks if term in c._lower or term in c._title_lower)
        idf[term] = math.log(1.0 + (n - df + 0.5) / (df + 0.5))

    hits: list[StudyHit] = []
    for chunk in chunks:
        score = 0.0
        dl = len(chunk.text)
        norm = BM25_K1 * (1.0 - BM25_B + BM25_B * dl / avgdl)
        for term in terms:
            tf = chunk._lower.count(term) + TITLE_TF_WEIGHT * chunk._title_lower.count(term)
            if not tf:
                continue
            score += idf[term] * tf * (BM25_K1 + 1.0) / (tf + norm)
        if score > 0:
            hits.append(StudyHit(chunk, score))
    hits.sort(key=lambda h: (-h.score, h.chunk.relative_path, h.chunk.start_line))
    return hits[: max(1, limit)]


def format_hits(hits: list[StudyHit], *, path_prefix: str = "study/", max_chars: int = 800) -> str:
    if not hits:
        return ""
    blocks: list[str] = []
    for idx, hit in enumerate(hits, start=1):
        c = hit.chunk
        head = f"[{idx}] {path_prefix}{c.relative_path}:{c.start_line}  《{c.title}》"
        if c.meta:
            head += f"  {c.meta}"
        body = c.text.strip()
        if len(body) > max_chars:
            body = body[:max_chars].rstrip() + "…"
        blocks.append(f"{head}\n{body}")
    return "\n\n".join(blocks)
