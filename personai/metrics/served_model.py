"""Was a call answered by another model than the one asked for?

A relay may serve a request with a cheaper model and say so only in its
reply's ``model`` field. Most vendors echo the name asked for, or its dated
or pinned version, which is the same model. Follows yetone/magpie's
``internal/usage/served.go`` (``Swapped``): normalise both names, compare,
and rule out the cases magpie lists as the same model under another name.
Pure: no I/O, no settings.
"""
from __future__ import annotations

import re

# What a vendor puts after a model's name for the version it answered with: a
# date, a build number, Bedrock's v1:0, latest, preview. Not v3 alone:
# deepseek-v3 is another model than deepseek-v2.
_VERSION_TAIL = re.compile(r'(?:[-_@:](?:\d{4}-\d{2}-\d{2}|\d{2}-\d{2}|\d{6,8}|\d{3,4}|v\d+:\d+|latest|preview|exp))+$')
# Bedrock's region and maker before a model's name (us.anthropic.claude-…).
_VENDOR_DOT = re.compile(r'^(?:(?:global|us-gov|[a-z]{2,4})\.)?(?:anthropic|amazon|meta|mistral|cohere|ai21|deepseek|qwen|openai|google|moonshotai|moonshot|minimax|nvidia|writer|xai|zai)\.')
# The context size some clients write after a name: claude-opus-5[1m].
_CONTEXT_TAIL = re.compile(r'\[[^\]]*\]$')
# A window offered beside the default: grok-4.7@500k.
_WINDOW_TAIL = re.compile(r'@\d+[km]?$')
# A region a vendor's id names its deployment by: deepseek-v4.1-flash-sg.
_REGION_TAIL = re.compile(r'[-_](?:sg|us|eu|cn|intl|global)$')
# A channel tag in brackets around an id: "deepseek-v4.1-flash (WB)", "[WB] …".
_TAG = re.compile(r'^\s*[\[【(（][^\]】)）]*[\]】)）]\s*|\s+[\[【(（][^\]】)）]*[\]】)）]\s*$')

# A vendor's own alias for one of its models, as its docs state it, spelled as
# _squash spells it. DeepSeek renamed V4.1 Flash deepseek-flash (2026-09-10).
_VENDOR_ALIAS = {'deepseekflash': 'deepseekv41flash'}


def _squash(name: str) -> str:
    return re.sub(r'[^0-9a-z]', '', name)


def bare_model(name: str) -> str:
    """A model's name without its maker or path, version, context size, case or channel tag."""
    m = _TAG.sub('', str(name or '').strip())
    m = _CONTEXT_TAIL.sub('', m.lower())
    m = _WINDOW_TAIL.sub('', m)
    if '/' in m:
        m = m.rsplit('/', 1)[1]
    m = _VENDOR_DOT.sub('', m)
    match = _VERSION_TAIL.search(m)
    if match and match.start() > 0:
        m = m[:match.start()]
    return m


def _region_tail(a: str, b: str) -> bool:
    """One of the two is the other with a region after it: the same model there."""
    ra, rb = _REGION_TAIL.sub('', a), _REGION_TAIL.sub('', b)
    return (ra != a) != (rb != b) and ra != '' and _squash(ra) == _squash(rb)


def _relay_renamed(a: str, b: str) -> bool:
    """The relay sold the model under a prefix of its own: moonshot-kimi-k3 answered as kimi-k3."""
    sb = _squash(b)
    if not sb or not re.search(r'\d', sb) or not re.search(r'[a-z]', sb):
        return False
    return any(a[i - 1] == '-' and _squash(a[i:]) == sb for i in range(1, len(a)))


def _vendor_alias(a: str, b: str) -> bool:
    sa, sb = _squash(a), _squash(b)
    return bool(sa and sb) and (_VENDOR_ALIAS.get(sa) == sb or _VENDOR_ALIAS.get(sb) == sa)


def swapped(sent: str, served: str) -> bool:
    """Whether ``served`` is another model than ``sent``, not the same under another spelling.

    False when either is empty: a reply that names no model says nothing.
    """
    a, b = bare_model(sent), bare_model(served)
    if not a or not b or a == 'auto':
        return False
    if _squash(a) == _squash(b):
        return False
    return not (_relay_renamed(a, b) or _vendor_alias(a, b) or _region_tail(a, b))
