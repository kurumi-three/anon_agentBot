"""What is left on each model service's account, for the usage page's balance cards.

Follows yetone/magpie (internal/provider/balance.go, balance_probe.go):

- An official API is known by its host and asked its own balance query with
  the provider's key (DeepSeek, Kimi, OpenRouter, SiliconFlow, StepFun, Zhipu
  and Z.ai, ModelScope, AiHubMix).
- A relay is probed with the key: sub2api's ``/v1/usage`` (``remaining``, USD),
  then new-api/one-api's ``/api/usage/token`` (``data.total_available`` in
  new-api units, 500000 to the dollar). The query that answered is remembered
  (a day for a hit, six hours for a miss).
- A relay whose key has no limit of its own (new-api's ``unlimited_quota``)
  tells nothing about the account from the key alone. When the reply carries
  the account's quota anyway (``user_quota``), that is shown; otherwise the
  card asks for the site's access token and user id, which ask new-api's
  ``/api/user/self`` (``data.quota``) or sub2api's ``/api/v1/user/profile``.

Every query is a GET to the provider's own host (or the vendor's documented
balance host), never following a redirect, with a short timeout. Results are
kept a minute; a read that fails for a passing reason (timeout, 429, 5xx,
no connection) shows the last good reading marked as such.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Iterable, Mapping, Optional
from urllib.parse import urlsplit

from personai.common.log import get_logger

_log = get_logger('balances')

NEW_API_UNITS_PER_USD = 500_000
TIMEOUT_SECONDS = 10.0
RESULT_TTL = 60.0
PROBE_HIT_TTL = 24 * 3600
PROBE_MISS_TTL = 6 * 3600
PROBE_CACHE = 'balance-probes.json'
LAST_GOOD_CACHE = 'balances.json'
SUB2API_KEY_USAGE = '/v1/usage'
NEW_API_KEY_USAGE = '/api/usage/token'
NEW_API_ACCOUNT = '/api/user/self'
SUB2API_ACCOUNT = '/api/v1/user/profile'
TOKEN_HINT = '在「设置 → 模型 → 余额查询」里填这个站的访问令牌和用户 ID（站点「个人设置」里能找到）'


class BalanceError(Exception):
    """A balance query that answered but gave no balance. ``passing`` errors keep the last reading."""

    def __init__(self, message: str, *, hint: str = '', passing: bool = False, hidden: bool = False) -> None:
        super().__init__(message)
        self.hint = hint
        self.passing = passing
        self.hidden = hidden  # nothing to show: no card at all


@dataclass
class Reading:
    text: str
    amount: Optional[float]
    currency: str
    parts: list[dict[str, str]] = field(default_factory=list)
    note: str = ''


@dataclass
class BalanceCard:
    id: str
    names: list[str]
    host: str
    kind: str  # official | relay | account
    ok: bool
    text: str = ''
    amount: Optional[float] = None
    currency: str = ''
    parts: list[dict[str, str]] = field(default_factory=list)
    note: str = ''
    error: str = ''
    hint: str = ''
    checkedAt: str = ''
    stale: bool = False


# --- reading replies -------------------------------------------------------

def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _sign(code: str) -> str:
    code = code.upper()
    return {'CNY': '¥', 'RMB': '¥', 'USD': '$'}.get(code, (code + ' ') if code else '')


def _currency_of(sign: str) -> str:
    return {'¥': 'CNY', '$': 'USD'}.get(sign, '')


def money(sign: str, value: float) -> str:
    return f'{sign}{value:.2f}'


def _json(body: bytes) -> Any:
    try:
        return json.loads(body.decode('utf-8', 'replace'))
    except ValueError as exc:
        raise BalanceError('回复不是 JSON') from exc


def _refusal(data: Any) -> Optional[str]:
    """new-api's {"success": false, "message": …}, at any status."""
    if isinstance(data, Mapping) and data.get('success') is False and str(data.get('message') or '').strip():
        return str(data['message']).strip()
    return None


def read_deepseek(body: bytes) -> Reading:
    """{"balance_infos":[{"currency":"CNY","total_balance":"110.00","granted_balance":"10.00","topped_up_balance":"100.00"}]}"""
    infos = (_json(body) or {}).get('balance_infos') or []
    amounts = []
    for info in infos:
        total = _number(info.get('total_balance')) if isinstance(info, Mapping) else None
        if total is None:
            continue
        amounts.append((str(info.get('currency') or '').upper(), total,
                        _number(info.get('granted_balance')), _number(info.get('topped_up_balance'))))
    if not amounts:
        raise BalanceError('回复里没有余额')
    # DeepSeek lists currencies in a changing order: one with money left first, then by code
    amounts.sort(key=lambda a: (a[1] <= 0, a[0]))
    parts = []
    for code, _total, granted, topped in amounts:
        if granted and topped is not None:
            parts += [{'label': '赠送', 'text': money(_sign(code), granted)},
                      {'label': '充值', 'text': money(_sign(code), topped)}]
    first = amounts[0]
    return Reading(' · '.join(money(_sign(code), total) for code, total, *_ in amounts),
                   first[1], first[0], parts)


def _field_reader(path: tuple[str, ...], sign: str) -> Callable[[bytes], Reading]:
    def read(body: bytes) -> Reading:
        value: Any = _json(body)
        for key in path:
            value = value.get(key) if isinstance(value, Mapping) else None
        amount = _number(value)
        if amount is None:
            raise BalanceError('回复里没有余额')
        return Reading(money(sign, amount), amount, _currency_of(sign))
    return read


def read_openrouter(body: bytes) -> Reading:
    """{"data":{"total_credits":20,"total_usage":3.5}}, dollars."""
    data = (_json(body) or {}).get('data') or {}
    credits = _number(data.get('total_credits'))
    if credits is None:
        raise BalanceError('回复里没有余额')
    left = credits - (_number(data.get('total_usage')) or 0.0)
    return Reading(money('$', left), left, 'USD')


def _siliconflow(sign: str, console: str) -> Callable[[bytes], Reading]:
    reader = _field_reader(('data', 'totalBalance'), sign)

    def read(body: bytes) -> Reading:
        data = _json(body)
        if isinstance(data, Mapping) and str(data.get('code')) == '20092':
            raise BalanceError('硅基流动已停用余额查询接口', hint=f'余额请到 {console} 查看')
        return reader(body)
    return read


def _zhipu(sign: str, payg: bool) -> Callable[[bytes], Reading]:
    def read(body: bytes) -> Reading:
        data = _json(body)
        if isinstance(data, Mapping) and data.get('success') is False:
            raise BalanceError(f"智谱拒绝了余额查询：{str(data.get('msg') or data.get('code') or '')}".rstrip('：'))
        report = data.get('data') if isinstance(data, Mapping) else None
        amount = _number(report.get('availableBalance')) if isinstance(report, Mapping) else None
        if amount is None:
            raise BalanceError('回复里没有余额')
        # reached only through the Anthropic endpoint, an empty account is a plan's key: no card
        if not payg and not any(_number(report.get(k)) for k in ('availableBalance', 'balance', 'rechargeAmount', 'giveAmount')):
            raise BalanceError('没有余额', hidden=True)
        return Reading(money(sign, amount), amount, _currency_of(sign))
    return read


def read_modelscope(body: bytes) -> Reading:
    data = (_json(body) or {}).get('data') or {}
    amount = _number(data.get('available_balance'))
    if amount is None:
        raise BalanceError('回复里没有余额')
    return Reading(f'{amount:g} 魔粒', amount, '')


def read_aihubmix_key(body: bytes) -> Reading:
    amount = _number((_json(body) or {}).get('total_usage'))  # what is left, despite the name
    if amount is None:
        raise BalanceError('回复里没有余额')
    if amount < 0:
        raise BalanceError('这个密钥不限额度，查不到账户余额', hint=TOKEN_HINT)
    return Reading(money('$', amount), amount, 'USD')


def read_sub2api_key(body: bytes) -> Reading:
    amount = _number((_json(body) or {}).get('remaining'))
    if amount is None:
        raise BalanceError('回复里没有余额')
    return Reading(money('$', amount), amount, 'USD')


def read_new_api_key(body: bytes) -> Reading:
    """/api/usage/token: what is left on the key, in new-api units."""
    data = _json(body)
    refused = _refusal(data)
    if refused:
        raise BalanceError(f'中转站拒绝了查询：{refused}')
    info = data.get('data') if isinstance(data, Mapping) else None
    if not isinstance(info, Mapping):
        raise BalanceError('回复里没有余额')
    if info.get('unlimited_quota') is True:
        # the key has no limit: what it says is left is meaningless (often
        # negative). Some relays add the account's own quota beside it.
        account = info.get('user_quota')
        left = _number(account.get('total_available')) if isinstance(account, Mapping) else None
        if left is not None:
            usd = left / NEW_API_UNITS_PER_USD
            return Reading(money('$', usd), usd, 'USD', note='账户余额')
        raise BalanceError('这个令牌不限额度，按令牌查不到账户余额', hint=TOKEN_HINT)
    left = _number(info.get('total_available'))
    if left is None:
        raise BalanceError('回复里没有余额')
    usd = left / NEW_API_UNITS_PER_USD
    return Reading(money('$', usd), usd, 'USD', note='令牌剩余')


def read_new_api_account(body: bytes) -> Reading:
    """/api/user/self with the access token: the account's quota, in new-api units."""
    data = _json(body)
    refused = _refusal(data)
    if refused:
        hint = '还要填用户 ID（站点「个人设置」里能找到）' if 'new-api-user' in refused.lower() else ''
        raise BalanceError(f'中转站拒绝了查询：{refused}', hint=hint)
    quota = _number((data.get('data') or {}).get('quota')) if isinstance(data, Mapping) else None
    if quota is None:
        raise BalanceError('回复里没有余额')
    usd = quota / NEW_API_UNITS_PER_USD
    return Reading(money('$', usd), usd, 'USD', note='账户余额')


def read_sub2api_account(body: bytes) -> Reading:
    data = _json(body)
    amount = _number((data.get('data') or {}).get('balance')) if isinstance(data, Mapping) else None
    if amount is None:
        raise BalanceError('回复里没有余额')
    return Reading(money('$', amount), amount, 'USD', note='账户余额')


# --- which query a provider is asked ---------------------------------------

@dataclass(frozen=True)
class Source:
    url: str
    read: Callable[[bytes], Reading]
    kind: str = 'official'
    gone_status: Optional[int] = None  # a status that means the query was retired
    gone: str = ''


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or '').lower()
    except ValueError:
        return ''


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f'{parts.scheme}://{parts.netloc}'


def official_source(base_url: str) -> Optional[Source]:
    """The balance query of an official API, known by its host (magpie's balanceSourceOf)."""
    host = _host(base_url)
    path = urlsplit(base_url).path.rstrip('/')
    table: dict[str, Source] = {
        'api.deepseek.com': Source('https://api.deepseek.com/user/balance', read_deepseek),
        'api.moonshot.cn': Source('https://api.moonshot.cn/v1/users/me/balance', _field_reader(('data', 'available_balance'), '¥')),
        'api.moonshot.ai': Source('https://api.moonshot.ai/v1/users/me/balance', _field_reader(('data', 'available_balance'), '$')),
        'openrouter.ai': Source('https://openrouter.ai/api/v1/credits', read_openrouter),
        'api.siliconflow.cn': Source('https://api.siliconflow.cn/v1/user/info', _siliconflow('¥', 'https://cloud.siliconflow.cn'),
                                     gone_status=410, gone='硅基流动已停用余额查询接口'),
        'api.siliconflow.com': Source('https://api.siliconflow.com/v1/user/info', _siliconflow('$', 'https://cloud.siliconflow.com'),
                                      gone_status=410, gone='SiliconFlow 已停用余额查询接口'),
        'api.stepfun.com': Source('https://api.stepfun.com/v1/accounts', _field_reader(('balance',), '¥')),
        'api.stepfun.ai': Source('https://api.stepfun.ai/v1/accounts', _field_reader(('balance',), '$')),
        'api-inference.modelscope.cn': Source('https://modelscope.cn/openapi/v1/magicubes/balance', read_modelscope),
        'aihubmix.com': Source('https://aihubmix.com/dashboard/billing/remain', read_aihubmix_key),
    }
    if host in ('open.bigmodel.cn', 'api.z.ai'):
        if '/api/coding/' in path + '/':
            return None  # a Coding Plan key: its plan has no balance
        sign = '$' if host == 'api.z.ai' else '¥'
        return Source(f'https://{host}/api/biz/account/query-customer-account-report',
                      _zhipu(sign, payg=path.endswith('/api/paas/v4')))
    return table.get(host)


def probe_allowed(base_url: str) -> bool:
    """A relay's own host: http(s), not loopback or a private address."""
    parts = urlsplit(base_url)
    host = (parts.hostname or '').lower()
    if parts.scheme not in ('http', 'https') or not host or host == 'localhost' or host.endswith('.local'):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return True
    return not (address.is_loopback or address.is_private or address.is_link_local)


# --- asking ----------------------------------------------------------------

def _authorization(token: str) -> str:
    """A new-api access token goes bare; a login JWT as a Bearer (magpie's balanceAuthorization)."""
    token = token.strip()
    if ' ' in token:
        return token
    if token.startswith('eyJ') and token.count('.') == 2:
        return 'Bearer ' + token
    return token


def _get(url: str, headers: Mapping[str, str]) -> tuple[int, bytes]:
    """GET with the key, never sending it anywhere else: the one redirect followed is
    to the same URL with a slash after it (a relay's /api/usage/token → /api/usage/token/)."""
    import httpx
    with httpx.Client(timeout=TIMEOUT_SECONDS, follow_redirects=False,
                      headers={'Accept': 'application/json', 'User-Agent': 'personai', **headers}) as client:
        reply = client.get(url)
        if reply.is_redirect and str(reply.next_request.url if reply.next_request else '') == url.rstrip('/') + '/':
            reply = client.get(url.rstrip('/') + '/')
        return reply.status_code, reply.content[:1_000_000]


def _passing_status(status: int) -> bool:
    return status == 429 or status >= 500


def _ask(source: Source, headers: Mapping[str, str]) -> Reading:
    try:
        status, body = _get(source.url, headers)
    except Exception as exc:  # noqa: BLE001  (timeouts, refused connections, TLS)
        raise BalanceError(f'连不上：{type(exc).__name__}', passing=True) from exc
    if source.gone_status and status == source.gone_status:
        raise BalanceError(source.gone)
    if status >= 300:
        refused = None
        try:
            refused = _refusal(json.loads(body.decode('utf-8', 'replace')))
        except ValueError:
            pass
        if status in (401, 403):
            raise BalanceError(f'密钥被拒绝（{status}）' + (f'：{refused}' if refused else ''))
        raise BalanceError(f'查询失败（{status}）' + (f'：{refused}' if refused else ''), passing=_passing_status(status))
    return source.read(body)


# --- remembered state ------------------------------------------------------

_lock = threading.Lock()
_results: dict[str, Any] = {'at': 0.0, 'signature': '', 'cards': None}
_probes: dict[str, Any] = {'loaded': False, 'by': {}}


def _cache_dir():
    from personai.config import get_personai_dir
    return get_personai_dir() / 'cache'


def _digest(*parts: str) -> str:
    return hashlib.sha256('\x00'.join(parts).encode('utf-8')).hexdigest()[:24]


def _read_cache(name: str) -> dict[str, Any]:
    try:
        data = json.loads((_cache_dir() / name).read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_cache(name: str, data: Mapping[str, Any]) -> None:
    from personai.common.storage import atomic_write_json
    try:
        atomic_write_json(_cache_dir() / name, dict(data))
    except OSError:
        _log.debug('余额缓存写入失败', exc_info=True)


def _probe_path(origin: str, key: str) -> Optional[str]:
    """The relay query that answered before; '' when none did; None when not known or expired."""
    with _lock:
        if not _probes['loaded']:
            _probes['by'] = _read_cache(PROBE_CACHE)
            _probes['loaded'] = True
        found = _probes['by'].get(_digest(origin, key))
    if isinstance(found, Mapping) and float(found.get('until') or 0) > time.time():
        return str(found.get('path') or '')
    return None


def _remember_probe(origin: str, key: str, path: str) -> None:
    with _lock:
        now = time.time()
        _probes['by'] = {k: v for k, v in _probes['by'].items()
                         if isinstance(v, Mapping) and float(v.get('until') or 0) > now}
        _probes['by'][_digest(origin, key)] = {'path': path, 'until': now + (PROBE_HIT_TTL if path else PROBE_MISS_TTL)}
        snapshot = dict(_probes['by'])
    _write_cache(PROBE_CACHE, snapshot)


def _relay_reading(base_url: str, key: str) -> Reading:
    origin = _origin(base_url)
    known = _probe_path(origin, key)
    if known == '':
        raise BalanceError('这个中转站没有可用的余额查询', hidden=True)
    paths = [known] if known else [SUB2API_KEY_USAGE, NEW_API_KEY_USAGE]
    reached, last_error = False, None
    for path in paths:
        read = read_sub2api_key if path == SUB2API_KEY_USAGE else read_new_api_key
        try:
            reading = _ask(Source(origin + path, read, kind='relay'), {'Authorization': f'Bearer {key}'})
        except BalanceError as exc:
            reached = reached or not exc.passing
            if not exc.passing and ('不限额度' in str(exc) or '拒绝' in str(exc)):
                # the query is there and answered: remember it, show why
                _remember_probe(origin, key, path)
                raise
            last_error = exc
            continue
        _remember_probe(origin, key, path)
        return reading
    if known:
        raise last_error or BalanceError('查询失败', passing=True)
    if reached:
        _remember_probe(origin, key, '')
    raise BalanceError('这个中转站没有可用的余额查询', hidden=True)


def _account_reading(base_url: str, token: str, user_id: str) -> Reading:
    origin = _origin(base_url)
    headers = {'Authorization': _authorization(token)}
    if user_id:
        headers['New-Api-User'] = user_id
    try:
        return _ask(Source(origin + NEW_API_ACCOUNT, read_new_api_account, kind='account'), headers)
    except BalanceError as exc:
        if '（404）' not in str(exc):
            raise
    return _ask(Source(origin + SUB2API_ACCOUNT, read_sub2api_account, kind='account'),
                {'Authorization': 'Bearer ' + token.strip().removeprefix('Bearer ').strip()})


# --- the cards -------------------------------------------------------------

@dataclass
class _Group:
    id: str
    names: list[str]
    base_url: str
    key: str
    token: str
    user_id: str


def _groups(providers: Iterable[Mapping[str, Any]]) -> list[_Group]:
    """Enabled providers with a key, one per account: the same host and key (and token) share a card."""
    groups: dict[str, _Group] = {}
    for provider in providers:
        base_url = str(provider.get('baseUrl') or '').strip()
        key = str(provider.get('apiKey') or '').strip()
        token = str(provider.get('balanceToken') or '').strip()
        if provider.get('enabled', True) is False or not base_url or not (key or token):
            continue
        if official_source(base_url) is None and not probe_allowed(base_url):
            continue
        account = _digest(_origin(base_url), key, token)
        name = str(provider.get('name') or provider.get('model') or '')
        if account in groups:
            if name and name not in groups[account].names:
                groups[account].names.append(name)
            continue
        groups[account] = _Group(str(provider.get('id') or account), [name] if name else [], base_url, key, token,
                                 str(provider.get('balanceUserId') or '').strip())
    return list(groups.values())


def _read_group(group: _Group) -> tuple[str, Reading]:
    if group.token:
        return 'account', _account_reading(group.base_url, group.token, group.user_id)
    source = official_source(group.base_url)
    if source is not None:
        return 'official', _ask(source, {'Authorization': f'Bearer {group.key}'})
    return 'relay', _relay_reading(group.base_url, group.key)


def _card(group: _Group, last_good: Mapping[str, Any]) -> Optional[BalanceCard]:
    host = _host(group.base_url)
    kind = 'official' if official_source(group.base_url) is not None else 'relay'
    now = time.strftime('%Y-%m-%dT%H:%M:%S%z')
    try:
        kind, reading = _read_group(group)
    except BalanceError as exc:
        if exc.hidden:
            return None
        card = BalanceCard(group.id, group.names, host, kind, False, error=str(exc), hint=exc.hint, checkedAt=now)
        kept = last_good.get(group.id)
        if exc.passing and isinstance(kept, Mapping):
            card.ok, card.stale = True, True
            card.text, card.amount, card.currency = str(kept.get('text') or ''), kept.get('amount'), str(kept.get('currency') or '')
            card.parts, card.note = list(kept.get('parts') or []), str(kept.get('note') or '')
            card.checkedAt = str(kept.get('checkedAt') or '')
        return card
    except Exception as exc:  # noqa: BLE001  (a reader that met an unexpected shape)
        _log.info('余额解析失败 %s: %s', host, exc)
        return BalanceCard(group.id, group.names, host, kind, False, error='回复格式无法识别', checkedAt=now)
    return BalanceCard(group.id, group.names, host, kind, True, reading.text, reading.amount, reading.currency,
                       reading.parts, reading.note, checkedAt=now)


def _signature(groups: list[_Group]) -> str:
    return _digest(*(f'{g.id}|{g.base_url}|{_digest(g.key)}|{_digest(g.token)}|{g.user_id}' for g in groups))


def provider_balances(providers: Optional[Iterable[Mapping[str, Any]]] = None, *, refresh: bool = False) -> list[dict[str, Any]]:
    """The balance cards of the configured services. Blocks up to about TIMEOUT_SECONDS; call off the UI thread."""
    if providers is None:
        from personai.common.settings_store import load_provider_settings
        providers = load_provider_settings().providers
    groups = _groups(providers)
    signature = _signature(groups)
    with _lock:
        if (not refresh and _results['cards'] is not None and _results['signature'] == signature
                and time.time() - _results['at'] < RESULT_TTL):
            return [dict(card) for card in _results['cards']]
    last_good = _read_cache(LAST_GOOD_CACHE)
    cards: list[BalanceCard] = []
    if groups:
        with ThreadPoolExecutor(max_workers=min(8, len(groups)), thread_name_prefix='balance') as pool:
            cards = [card for card in pool.map(lambda g: _card(g, last_good), groups) if card is not None]
    fresh = {card.id: {'text': card.text, 'amount': card.amount, 'currency': card.currency, 'parts': card.parts,
                       'note': card.note, 'checkedAt': card.checkedAt}
             for card in cards if card.ok and not card.stale}
    if fresh:
        live = {g.id for g in groups}
        _write_cache(LAST_GOOD_CACHE, {**{k: v for k, v in last_good.items() if k in live}, **fresh})
    result = [asdict(card) for card in cards]
    with _lock:
        _results.update(at=time.time(), signature=signature, cards=result)
    return [dict(card) for card in result]


def forget_balances() -> None:
    """Ask again next time: a provider's key, token or address changed."""
    with _lock:
        _results.update(at=0.0, cards=None)
