"""Human-like QQ reply splitting and typing-delay pacing.

Long replies read like a formal announcement when sent as a single wall of text.
When enabled, ordinary conversational replies are split along natural paragraph
or sentence boundaries into 2-3 bubbles separated by a brief typing pause.
Structured content (code blocks, multi-item lists, URLs) stays intact.
"""
from __future__ import annotations

import random
import re

MAX_NATURAL_PARTS = 3
MIN_SPLIT_LENGTH = 28
MIN_PART_LENGTH = 8
MAX_BUBBLE_CHARS = 180

_LIST_LINE_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)、])\s+", re.MULTILINE)
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
# Split after Chinese/English terminal punctuation (including trailing quotes/kaomoji fillers)
_SENTENCE_SPLIT_RE = re.compile(
    r"(?<=[。！？!?~～…])(?=(?:\s*[^\s。！？!?~～…）」』”’\])）】]))"
)


def _should_keep_single(text: str) -> bool:
    stripped = text.strip()
    if len(stripped) < MIN_SPLIT_LENGTH:
        return True
    if "```" in stripped:
        return True
    if len(_LIST_LINE_RE.findall(stripped)) >= 2:
        return True
    if _URL_RE.search(stripped):
        return True
    return False


def _merge_tiny_parts(parts: list[str], *, min_chars: int = MIN_PART_LENGTH) -> list[str]:
    merged: list[str] = []
    for raw in parts:
        piece = raw.strip()
        if not piece:
            continue
        if merged and len(piece) < min_chars:
            sep = " " if (merged[-1][-1].isascii() and piece[0].isascii()) else ""
            merged[-1] = merged[-1] + sep + piece
        else:
            merged.append(piece)
    if len(merged) >= 2 and len(merged[0]) < min_chars:
        sep = " " if (merged[0][-1].isascii() and merged[1][0].isascii()) else ""
        merged[0] = merged[0] + sep + merged[1]
        del merged[1]
    return merged


def _pack_sentences(sentences: list[str], max_parts: int) -> list[str]:
    cleaned = [s.strip() for s in sentences if s.strip()]
    if len(cleaned) <= 1:
        return cleaned
    if len(cleaned) <= max_parts:
        return _merge_tiny_parts(cleaned)

    total_len = sum(len(s) for s in cleaned)
    target = max(24, total_len // max_parts)
    groups: list[str] = []
    current = ""
    for index, sent in enumerate(cleaned):
        remaining_sents = len(cleaned) - index
        remaining_slots = max_parts - len(groups)
        if not current:
            current = sent
            continue
        sep = "\n" if ("\n" in current or "\n" in sent) else ""
        candidate = current + sep + sent
        # Keep packing if we are on the final slot, or current chunk is still short.
        if remaining_slots <= 1:
            current = candidate
        elif len(current) < target and len(candidate) <= MAX_BUBBLE_CHARS and remaining_sents >= remaining_slots:
            current = candidate
        else:
            groups.append(current)
            current = sent
    if current:
        groups.append(current)
    return _merge_tiny_parts(groups)


def split_natural_reply(text: str, *, max_parts: int = MAX_NATURAL_PARTS) -> list[str]:
    """Split a conversational QQ reply into 1..max_parts natural short bubbles."""
    stripped = str(text or "").strip()
    if not stripped:
        return []
    limit = max(1, min(int(max_parts), 4))
    if limit == 1 or _should_keep_single(stripped):
        return [stripped]

    # 1. Explicit paragraph breaks (\n\n) are the strongest natural pause cue.
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", stripped) if p.strip()]
    if len(paragraphs) >= 2:
        packed = _pack_sentences(paragraphs, limit)
        if len(packed) >= 2:
            return packed

    # 2. Single-newline breaks (when model outputs 2-3 casual lines).
    lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
    if len(lines) >= 2:
        packed = _pack_sentences(lines, limit)
        if len(packed) >= 2:
            return packed

    # 3. Split along sentence punctuation inside a single paragraph.
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(stripped) if s.strip()]
    if len(sentences) >= 2:
        packed = _pack_sentences(sentences, limit)
        if len(packed) >= 2:
            return packed

    return [stripped]


def typing_delay_seconds(chunk: str, *, rng: random.Random | None = None) -> float:
    """Estimate a natural typing pause (0.7s-2.2s) before sending the next bubble."""
    length = len(str(chunk or "").strip())
    base = 0.75 + min(1.15, length * 0.025)
    jitter = (rng or random).uniform(-0.15, 0.25)
    return round(max(0.65, min(2.2, base + jitter)), 2)
