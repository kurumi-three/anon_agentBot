"""Bounded local text retrieval, not an embedding or visual selection model."""
from __future__ import annotations

from collections import Counter
import math
import re
import unicodedata


MAX_QUERY_CHARS = 160
MAX_CANDIDATES = 5
_ALIASES = {
    'happy': ('开心', '高兴', '快乐', '庆祝', '欢呼', '好耶', '恭喜'),
    'agree': ('赞同', '同意', '确认', '收到', '好的', '没问题', '点头', '认可'),
    'confused': ('疑惑', '困惑', '疑问', '问号', '不明白', '不理解'),
    'sad': ('难过', '伤心', '遗憾', '委屈'),
    'comfort': ('安慰', '鼓励', '抱抱', '拥抱', '陪伴', '别难过', '别自责', '辛苦了'),
    'thanks': ('感谢', '谢谢', '感激', '谢啦'),
    'surprised': ('惊讶', '震惊', '吃惊', '惊喜', '意外'),
    'neutral': ('日常', '打招呼', '你好', '再见', '晚安', '早安'),
}
_STOP = frozenset(('表情', '图片', '发送', '回复', '一张', '一个', '希望', '想要',
                   '使用', '适合', '对方', '表示', '可以', '时候', '一下',
                   'emoji', 'meme', 'image', 'sticker', 'send', 'please',
                   'the', 'and', 'for', 'with', 'to', 'a', 'of'))
_WORDS = re.compile(r'[a-z0-9]+|[\u3400-\u9fff]+')


def _normal(text: str) -> str:
    return unicodedata.normalize('NFKC', text).casefold()


def _tokens(text: str) -> Counter:
    terms = []
    for word in _WORDS.findall(_normal(text)):
        if word.isascii():
            terms.append(word)
        else:
            if 2 <= len(word) <= 12:
                terms.append(word)
            for size in (2, 3):
                terms.extend(word[i:i + size] for i in range(len(word) - size + 1))
    return Counter(term for term in terms if term not in _STOP)


def _has_alias(text: str, alias: str) -> bool:
    if alias.isascii():
        return bool(re.search(r'\b' + re.escape(alias) + r'\b', text))
    start = text.find(alias)
    while start >= 0:
        # Skip explicit excluded intent aliases, not a general negation parser.
        if not text[max(0, start - 4):start].endswith(('不要', '避免', '不想', '不是', '别')):
            return True
        start = text.find(alias, start + len(alias))
    return False


def rank(items: list[dict], query: str, *, recent: tuple[str, ...] = ()) -> list[dict]:
    """Rank labeled metadata with weighted BM25 and a small intent vocabulary."""
    if not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY_CHARS:
        raise ValueError('请用不超过 160 字的简短表达意图检索表情。')
    text = _normal(query)
    intents = {key for key, aliases in _ALIASES.items()
               if any(_has_alias(text, alias) for alias in (key, *aliases))}
    query_terms = set(_tokens(text))
    for intent in intents:
        for alias in (intent, *_ALIASES[intent]):
            query_terms.update(_tokens(alias))
    if not query_terms:
        return []

    documents = []
    for item in items:
        emotions = set(item.get('emotions') or ())
        if intents and not emotions.intersection(intents):
            continue
        labels = ' '.join(key + ' ' + _ALIASES[key][0] for key in emotions if key in _ALIASES)
        fields = ((item.get('name', '')[:80], 2),
                  (' '.join(item.get('tags', [])[:12]), 3),
                  (item.get('description', '')[:160], 1), (labels, 2))
        terms = Counter()
        for field, weight in fields:
            terms.update({term: count * weight for term, count in _tokens(field).items()})
        if terms:
            documents.append((item, terms))
    if not documents:
        return []

    frequency = Counter(term for _, terms in documents for term in terms)
    average_length = sum(sum(terms.values()) for _, terms in documents) / len(documents)
    scored = []
    for item, terms in documents:
        score = 0.0
        length = sum(terms.values())
        for term in sorted(query_terms.intersection(terms)):
            count = terms[term]
            inverse = math.log(1 + (len(documents) - frequency[term] + .5) / (frequency[term] + .5))
            score += inverse * count * 2.2 / (count + 1.2 * (.25 + .75 * length / average_length))
        if score > 0:
            if item['id'] in recent:
                score *= .75
            scored.append((score, item))
    scored.sort(key=lambda entry: (-entry[0], entry[1]['id']))
    return [item for _, item in scored]
