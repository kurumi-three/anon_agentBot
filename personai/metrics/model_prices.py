"""List prices of models, so usage is costed without the user typing prices.

Follows yetone/magpie (internal/catalog): prices come from models.dev's
api.json, USD per million tokens. A model is priced at its maker's own list
price (magpie's MakerPriced): the entry of a models.dev provider that is the
maker's own API (deepseek, xai, alibaba-cn …) whose id or canonical_model_id
is the model asked for. A relay's call is costed at that list price too, which
is why the page says "≈ list price"; a relay's markup is the provider's
optional rate (``priceRate``).

The list ships with the app (``model-prices.json``, written by
tools/model_prices.py) and is refreshed from models.dev at most once a day
into the data directory. Reading never waits on the network: a refresh runs
on its own thread, and a failed one is tried again later. The USD→CNY rate is
fetched the same way from open.er-api.com (magpie's internal/fx), with a
fixed fallback until one has been learnt.
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Mapping, Optional

from personai.common.log import get_logger

_log = get_logger('model_prices')

SOURCE_URL = 'https://models.dev/api.json'
FX_URL = 'https://open.er-api.com/v6/latest/USD'
BUNDLED = Path(__file__).with_name('model-prices.json')
CACHE_NAME = 'model-prices.json'
FX_CACHE_NAME = 'fx-rate.json'
# magpie: the catalog is stale after a day, the rate after 12 hours; a failed
# fetch is not tried again for a while.
STALE_AFTER = 24 * 3600
FX_STALE_AFTER = 12 * 3600
RETRY_AFTER = 30 * 60
FALLBACK_CNY_PER_USD = 7.2
_PRICE_FIELDS = ('input', 'output', 'cache_read', 'cache_write')
# A date a vendor ends a snapshot's id with: -0813, -1017, -20261017, -2026-10-17.
_SNAPSHOT = re.compile(r'-(?:(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])|20\d{2}-?(?:0[1-9]|1[0-2])-?(?:0[1-9]|[12]\d|3[01]))$')
# A window mark after a relay's id: deepseek-v4.1-flash[1m].
_WINDOW_MARK = re.compile(r'\[[0-9.]+[km]?\]$')
# Bedrock's geography before a profile's id (apac.anthropic.claude-…).
_GEOS = ('global.', 'us.', 'us-gov.', 'eu.', 'apac.', 'jp.', 'au.', 'ca.', 'in.')
# A relay's channel word before a model's id: nyro-gpt-5.5, claude-deepseek-v4.1-flash.
_CHANNEL = re.compile(r'^[a-z]{2,24}-')


# --- catalog ---------------------------------------------------------------

def own_api(provider_id: str, maker: str) -> bool:
    """Whether a models.dev provider is the maker's own API: its id, or its id and a region."""
    pid, maker = provider_id.lower(), maker.lower()
    return bool(maker) and (pid == maker or pid.startswith(maker + '-')) and '-plan' not in pid


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def _slim_cost(cost: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    out: dict[str, Any] = {key: value for key in _PRICE_FIELDS if (value := _number(cost.get(key))) is not None}
    if not out.get('input') and not out.get('output'):
        return None  # a $0 entry is a free tier, not what the model costs (magpie)
    tiers = []
    for tier in cost.get('tiers') or []:
        spec = tier.get('tier') if isinstance(tier, Mapping) else None
        size = _number(spec.get('size')) if isinstance(spec, Mapping) and spec.get('type') == 'context' else None
        if size is None:
            continue
        tiers.append({'above': int(size), **{key: value for key in _PRICE_FIELDS
                                             if (value := _number(tier.get(key))) is not None}})
    if tiers:
        out['tiers'] = sorted(tiers, key=lambda item: item['above'])
    return out


def slim_catalog(raw: Mapping[str, Any], fetched_at: str) -> dict[str, Any]:
    """models.dev's api.json → the makers' own priced models, as stored."""
    providers: dict[str, Any] = {}
    for provider_id, provider in raw.items():
        if not isinstance(provider, Mapping) or not isinstance(provider.get('models'), Mapping):
            continue
        for model_id, model in provider['models'].items():
            if not isinstance(model, Mapping) or not isinstance(model.get('cost'), Mapping):
                continue
            canonical = str(model.get('canonical_model_id') or '')
            maker = canonical.split('/', 1)[0] if '/' in canonical else ''
            cost = _slim_cost(model['cost'])
            if cost is None or not own_api(provider_id, maker):
                continue
            entry = providers.setdefault(provider_id, {'api': str(provider.get('api') or ''), 'models': {}})
            entry['models'][str(model_id)] = {'canonical': canonical, 'cost': cost}
    return {'source': SOURCE_URL, 'fetchedAt': fetched_at, 'providers': providers}


def validate(data: Any) -> None:
    if not isinstance(data, Mapping) or not isinstance(data.get('providers'), Mapping) or not data['providers']:
        raise ValueError('no providers')
    if not isinstance(data.get('fetchedAt'), str):
        raise ValueError('no fetchedAt')
    for provider_id, provider in data['providers'].items():
        if not isinstance(provider, Mapping) or not isinstance(provider.get('models'), Mapping):
            raise ValueError(f'{provider_id}: no models')
        for model_id, model in provider['models'].items():
            cost = model.get('cost') if isinstance(model, Mapping) else None
            if not isinstance(cost, Mapping) or _number(cost.get('input')) is None and _number(cost.get('output')) is None:
                raise ValueError(f'{provider_id}/{model_id}: no cost')


def bare_id(model: str) -> str:
    m = str(model or '').strip().lower()
    m = m.rsplit('/', 1)[-1]
    for geo in _GEOS:
        if m.startswith(geo) and '.' in m[len(geo):]:
            m = m[len(geo):]
            break
    return m


def _dashed(model: str) -> str:
    return model.replace('.', '-')


class PriceIndex:
    """Looks a model up by its bare id, its canonical id, and either with dots as dashes."""

    def __init__(self, data: Mapping[str, Any]) -> None:
        self.fetched_at = str(data.get('fetchedAt') or '')
        self._by: dict[str, dict[str, Any]] = {}
        ambiguous: set[str] = set()

        def add(key: str, cost: dict[str, Any], provider_id: str, rank: int) -> None:
            for k in {key, _dashed(key)}:
                was = self._by.get(k)
                if was is None or rank < was['rank']:
                    self._by[k] = {'cost': cost, 'provider': provider_id, 'rank': rank}
                    ambiguous.discard(k)
                elif rank == was['rank'] and was['cost'] != cost:
                    ambiguous.add(k)  # two own APIs disagree: name neither (magpie's agree())

        for provider_id in sorted(data.get('providers') or {}):
            provider = data['providers'][provider_id]
            for model_id, model in (provider.get('models') or {}).items():
                cost, canonical = model['cost'], bare_id(model.get('canonical') or '')
                # an id the maker lists beats one its canonical names, and a
                # region's catalog (alibaba-cn) yields to the maker's own (alibaba)
                region = 1 if '-' in provider_id else 0
                add(bare_id(model_id), cost, provider_id, region)
                if canonical:
                    add(canonical, cost, provider_id, 2 + region)
                    snapshot = _SNAPSHOT.sub('', _dashed(canonical))
                    if snapshot != _dashed(canonical):
                        add(snapshot, cost, provider_id, 4 + region)
        for key in ambiguous:
            self._by.pop(key, None)

    def __len__(self) -> int:
        return len(self._by)

    def lookup(self, model: str) -> Optional[dict[str, Any]]:
        """The list price of a model as a call names it, or None."""
        b = bare_id(model)
        if not b:
            return None
        for want in self._candidates(b):
            found = self._by.get(want) or self._by.get(_dashed(want))
            if found is not None:
                return found['cost']
        return None

    def _candidates(self, b: str):
        yield b
        for cut in ('(', ':'):
            if cut in b and b.index(cut) > 0:
                yield b[:b.index(cut)].strip()
        unmarked = _WINDOW_MARK.sub('', b)
        if unmarked != b:
            yield unmarked
        # a relay's prefix before a known model's id; only when what is left
        # names a version, so "claude-auto" is not "auto" (magpie's renamed())
        match = _CHANNEL.match(unmarked)
        if match:
            rest = unmarked[match.end():]
            if re.search(r'\d', rest):
                yield rest


# --- cost ------------------------------------------------------------------

def flat_price(cost: Mapping[str, Any], prompt_tokens: int) -> dict[str, float]:
    """The flat USD price a request of ``prompt_tokens`` input is billed at (its highest tier)."""
    flat = {key: float(cost.get(key) or 0.0) for key in _PRICE_FIELDS}
    for tier in cost.get('tiers') or []:
        if prompt_tokens > int(tier.get('above') or 0):
            flat = {key: float(tier.get(key, flat[key]) or 0.0) for key in _PRICE_FIELDS}
    if 'cache_read' not in cost:
        flat['cache_read'] = flat['input']
    return flat


def list_cost_usd(row: Mapping[str, Any], cost: Mapping[str, Any]) -> float:
    """A call's cost in USD at a models.dev price. Cached input is billed at the cache price."""
    prompt = max(0, int(row['prompt_tokens'] or 0))
    cached = min(max(0, int(row['cached_tokens'] or 0)), prompt)
    output = max(0, int(row['completion_tokens'] or 0))
    flat = flat_price(cost, prompt)
    return ((prompt - cached) * flat['input'] + cached * flat['cache_read'] + output * flat['output']) / 1_000_000


# --- loading and refreshing -------------------------------------------------

_lock = threading.Lock()
_state: dict[str, Any] = {'index': None, 'mtime': None, 'fx': None, 'fx_mtime': None,
                          'fetching': False, 'fx_fetching': False, 'tried': 0.0, 'fx_tried': 0.0}


def _cache_path() -> Path:
    from personai.config import get_personai_dir
    return get_personai_dir() / 'cache' / CACHE_NAME


def _fx_path() -> Path:
    from personai.config import get_personai_dir
    return get_personai_dir() / 'cache' / FX_CACHE_NAME


def _read(path: Path) -> Optional[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        validate(data)
        return data
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        _log.warning('价表文件无效，改用随包价表: %s', path)
        return None


def price_index() -> PriceIndex:
    """The current price list: the refreshed copy when there is one, else the bundled one."""
    cache = _cache_path()
    try:
        mtime = cache.stat().st_mtime
    except OSError:
        mtime = None
    with _lock:
        index = _state['index']
        if index is not None and _state['mtime'] == mtime:
            return index
    data = _read(cache) if mtime is not None else None
    if data is None:
        data = _read(BUNDLED) or {'providers': {}, 'fetchedAt': ''}
    index = PriceIndex(data)
    with _lock:
        _state['index'], _state['mtime'] = index, mtime
    return index


def cny_per_usd() -> tuple[float, bool]:
    """(rate, learnt): the last fetched USD→CNY rate, else the fallback and False."""
    path = _fx_path()
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return FALLBACK_CNY_PER_USD, False
    with _lock:
        if _state['fx'] is not None and _state['fx_mtime'] == mtime:
            return _state['fx'], True
    try:
        rate = _number(json.loads(path.read_text(encoding='utf-8')).get('cny'))
    except (OSError, ValueError, AttributeError):
        rate = None
    if not rate:
        return FALLBACK_CNY_PER_USD, False
    with _lock:
        _state['fx'], _state['fx_mtime'] = rate, mtime
    return rate, True


def fetch_catalog(timeout: float = 30) -> dict[str, Any]:
    # httpx reads the system proxy itself (trust_env), as the model requests do
    import httpx
    with httpx.Client(timeout=timeout, follow_redirects=True, headers={'User-Agent': 'personai'}) as client:
        reply = client.get(SOURCE_URL)
        reply.raise_for_status()
        if len(reply.content) > 64 * 1024 * 1024:
            raise ValueError('price list too large')
        data = reply.json()
    if not isinstance(data, dict):
        raise ValueError('price list is not an object')
    return data


def _fetch_fx(timeout: float = 15) -> float:
    import httpx
    with httpx.Client(timeout=timeout, follow_redirects=True, headers={'User-Agent': 'personai'}) as client:
        reply = client.get(FX_URL)
        reply.raise_for_status()
        rate = _number((reply.json().get('rates') or {}).get('CNY'))
    if not rate or not 1 <= rate <= 20:
        raise ValueError('no CNY rate')
    return rate


def _age(path: Path) -> Optional[float]:
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return None


def refresh_in_background() -> None:
    """Fetch the price list and the rate if stale, on a thread of their own. Never blocks.

    PERSONAI_PRICE_REFRESH=0 turns it off (the local test suite does), leaving
    the bundled list and the fallback rate.
    """
    from personai.common.storage import atomic_write_json

    if os.environ.get('PERSONAI_PRICE_REFRESH', '1').strip() == '0':
        return
    now = time.time()
    jobs = []
    with _lock:
        age = _age(_cache_path())
        if (age is None or age > STALE_AFTER) and not _state['fetching'] and now - _state['tried'] > RETRY_AFTER:
            _state['fetching'], _state['tried'] = True, now
            jobs.append('catalog')
        fx_age = _age(_fx_path())
        if (fx_age is None or fx_age > FX_STALE_AFTER) and not _state['fx_fetching'] and now - _state['fx_tried'] > RETRY_AFTER:
            _state['fx_fetching'], _state['fx_tried'] = True, now
            jobs.append('fx')
    if not jobs:
        return

    def run() -> None:
        for job in jobs:
            try:
                if job == 'catalog':
                    data = slim_catalog(fetch_catalog(), time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()))
                    validate(data)
                    atomic_write_json(_cache_path(), data, indent=0)
                    _log.info('价表已更新：%d 家原厂', len(data['providers']))
                else:
                    atomic_write_json(_fx_path(), {'cny': _fetch_fx(), 'fetchedAt': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())})
            except Exception as exc:  # noqa: BLE001
                _log.info('%s 更新失败，稍后再试: %s', '价表' if job == 'catalog' else '汇率', exc)
            finally:
                with _lock:
                    _state['fetching' if job == 'catalog' else 'fx_fetching'] = False

    threading.Thread(target=run, name='model-prices-refresh', daemon=True).start()
