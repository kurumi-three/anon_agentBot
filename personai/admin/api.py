"""Browser management API. Mounted on the existing authenticated Agent API."""
from __future__ import annotations

from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator

from personai.admin import store as store


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class Revision(Input):
    revision: str = Field(min_length=64, max_length=64)


class ApprovalRuleEdit(Input):
    revision: int = Field(ge=1)
    effect: Literal['allow', 'ask', 'deny', 'revoke']


class MemoryEdit(Revision):
    category: Literal['facts', 'habits', 'conversations']
    locator: dict[str, Any]
    title: str = Field(default='', max_length=4000)
    text: str = Field(default='', max_length=6000)


class SettingsEdit(Revision):
    selectedProviderId: str = Field(max_length=200)
    autoMemoryEnabled: StrictBool
    conversationHabitsEnabled: StrictBool


class FallbackEdit(Revision):
    # 0020: no switch; the list is the choice. Accepted from older pages, ignored.
    enabled: StrictBool | None = None
    providers: list[str] = Field(max_length=10)


class ProviderPricing(Input):
    input: float = Field(ge=0, le=100_000, allow_inf_nan=False)
    output: float = Field(ge=0, le=100_000, allow_inf_nan=False)
    cachedInput: float | None = Field(default=None, ge=0, le=100_000, allow_inf_nan=False)


class ProviderEdit(Revision):
    id: str = Field(default='', max_length=200)
    name: str = Field(min_length=1, max_length=100)
    baseUrl: str = Field(min_length=1, max_length=2000)
    model: str = Field(min_length=1, max_length=200)
    protocol: Literal["openai", "openai-responses", "anthropic"] = "openai"
    thinkingMode: Literal["default", "disabled", "enabled"] = "default"
    temperature: float = Field(default=0.7, ge=0, le=2, allow_inf_nan=False)
    enabled: StrictBool = True
    supportsImages: StrictBool = False
    # Manual override. None means use a detected window if available.
    contextWindow: StrictInt | None = Field(default=None, ge=1_000, le=10_000_000)
    # From the selected model in the catalog; absent keeps a same-scope observation.
    detectedContextWindow: StrictInt | None = Field(default=None, ge=1_000, le=10_000_000)
    # 2026-11-16: a relay's rate on the makers' list prices ("0.5 倍"). None = 1.
    priceRate: float | None = Field(default=None, ge=0.001, le=100, allow_inf_nan=False)
    # The user's own prices, yuan per million tokens; they beat the list price.
    # None = use the list price. Both input and output, or neither.
    pricing: ProviderPricing | None = None
    # A relay site's access token and user id for its account balance
    # (new-api /api/user/self). None = keep; "" = remove.
    balanceToken: str | None = Field(default=None, max_length=8000, repr=False)
    balanceUserId: str | None = Field(default=None, max_length=40, pattern=r'^\d*$')
    credential: str | None = Field(default=None, max_length=8000, repr=False)

    @field_validator('name', 'model', 'baseUrl')
    @classmethod
    def nonempty(cls, value):
        if not value.strip():
            raise ValueError('不能为空')
        return value.strip()

    @field_validator('baseUrl')
    @classmethod
    def valid_url(cls, value):
        parsed = urlsplit(value)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError('请输入不含凭据或参数的 HTTP(S) 服务地址')
        return value


class ProviderCheck(Input):
    operation: Literal['test', 'models']
    id: str = Field(default='', max_length=200)
    revision: str = Field(default='', max_length=64)
    baseUrl: str = Field(min_length=1, max_length=2000)
    model: str = Field(default='', max_length=200)
    protocol: Literal["openai", "openai-responses", "anthropic"] = "openai"
    thinkingMode: Literal["default", "disabled", "enabled"] = "default"
    temperature: float = Field(default=0.7, ge=0, le=2, allow_inf_nan=False)
    credential: str | None = Field(default=None, max_length=8000, repr=False)

    @field_validator('baseUrl')
    @classmethod
    def valid_url(cls, value):
        return ProviderEdit.valid_url(value.strip())


class RecallPreview(Input):
    sessionId: str = Field(min_length=1, max_length=200)
    query: str = Field(min_length=1, max_length=2000)

    @field_validator('query')
    @classmethod
    def nonempty(cls, value):
        if not value.strip():
            raise ValueError('请输入要试搜的问题')
        return value.strip()


def register_admin_routes(app, *, require_auth, success, sanitizer, tasks):
    from personai.agent.api import ApiProblem
    from personai.metrics import usage_stats

    router = APIRouter(prefix='/api/v1/admin', dependencies=[Depends(require_auth)])

    def operation(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except store.EditConflict as exc:
            raise ApiProblem(409, 'edit_conflict', str(exc)) from None
        except ValueError as exc:
            raise ApiProblem(422, 'invalid_request', str(exc)) from None

    # Synchronous endpoints run in Starlette's worker pool, not the event loop
    # that also serves live agent WebSockets.
    @router.get('/logs')
    def logs(request: Request, q: str = '', level: Literal['', 'DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'] = '',
             offset: int = 0, limit: int = 100):
        return success(request, store.logs(q[:200], level, max(0, offset), max(1, min(200, limit)), sanitizer))

    @router.get('/usage')
    def usage(request: Request, days: int = 30):
        return success(request, usage_stats.usage_overview(max(0, days)))

    @router.get('/pages')
    def pages(request: Request):
        """Admin pages declared by installed official plugins (decision 0017)."""
        from personai.services.plugin_host_service import get_application_plugins
        return success(request, {'items': get_application_plugins().admin_pages()})

    @router.get('/balances')
    def balances(request: Request, refresh: bool = False):
        from personai.providers.balances import provider_balances
        return success(request, {'cards': provider_balances(refresh=refresh)})

    @router.get('/memories')
    def memories(request: Request, category: Literal['facts', 'habits', 'conversations'] = 'facts',
                 q: str = '', offset: int = 0, before: int = 0, limit: int = 50):
        limit, offset = max(1, min(100, limit)), max(0, offset)
        if category == 'conversations':
            return success(request, store.episode_rows(q[:200], max(0, before), limit))
        rows = sanitizer(store.fact_rows() if category == 'facts' else store.habit_rows())
        if q:
            rows = [r for r in rows if q[:200].casefold() in (r['title'] + ' ' + r['text']).casefold()]
        return success(request, {'items': rows[offset:offset + limit], 'total': len(rows)})

    @router.get('/memories/pending')
    def pending_memories(request: Request):
        from personai.memory import facts
        rows = facts.list_pending_memories()
        return success(request, {'items': rows, 'total': len(rows)})

    @router.post('/memories/pending/{identifier}/confirm')
    def confirm_pending(identifier: str, request: Request):
        from personai.memory import facts
        if not operation(facts.confirm_pending_memory, identifier):
            raise ApiProblem(404, 'not_found', '待确认记忆不存在或已处理。')
        return success(request, {'confirmed': True})

    @router.delete('/memories/pending/{identifier}')
    def reject_pending(identifier: str, request: Request):
        from personai.memory import facts
        if not operation(facts.reject_pending_memory, identifier):
            raise ApiProblem(404, 'not_found', '待确认记忆不存在或已处理。')
        return success(request, {'rejected': True})

    def edit_memory(body, *, delete=False):
        if not delete and not body.text.strip():
            raise ApiProblem(422, 'invalid_request', '记忆内容不能为空。')
        loc = body.locator
        if body.category == 'facts':
            valid = (set(loc) == {'bucket', 'key', 'scope'} and isinstance(loc['bucket'], str)
                     and isinstance(loc['scope'], str) and type(loc['key']) in (str, int))
            edit = store.edit_fact
        else:
            key = 'key' if body.category == 'habits' else 'turnId'
            valid = set(loc) == {key} and isinstance(loc[key], str) and bool(loc[key])
            edit = store.edit_habit if body.category == 'habits' else store.edit_episode
        if not valid:
            raise ApiProblem(422, 'invalid_request', '记忆条目标识无效。')
        if body.category == 'conversations' and not delete and not body.title.strip():
            raise ApiProblem(422, 'invalid_request', '用户原话不能为空。')
        args = {'text': body.text, 'delete': delete}
        if body.category != 'habits':
            args['title'] = body.title
        operation(edit, loc, body.revision, **args)

    @router.put('/memories')
    def correct_memory(body: MemoryEdit, request: Request):
        edit_memory(body)
        return success(request, {'saved': True})

    @router.delete('/memories')
    def delete_memory(body: MemoryEdit, request: Request):
        edit_memory(body, delete=True)
        return success(request, {'deleted': True})

    @router.get('/approval-rules')
    def approval_rules(request: Request):
        from personai.agent.file_permissions import list_approval_rules
        return success(request, {'items': list_approval_rules()})

    @router.put('/approval-rules/{rule_id}')
    def change_approval_rule(rule_id: int, body: ApprovalRuleEdit, request: Request):
        from personai.agent.file_permissions import ApprovalRuleConflict, edit_approval_rule, list_approval_rules
        try:
            edit_approval_rule(rule_id, body.revision, body.effect)
        except ApprovalRuleConflict as exc:
            raise ApiProblem(409, 'edit_conflict', str(exc)) from None
        return success(request, {'items': list_approval_rules()})

    @router.get('/settings')
    def settings(request: Request):
        return success(request, store.settings_snapshot())

    @router.put('/settings')
    def save_settings(body: SettingsEdit, request: Request):
        return success(request, operation(store.save_settings, body))

    @router.get('/fallback')
    def fallback(request: Request):
        return success(request, store.fallback_snapshot())

    @router.put('/fallback')
    def save_fallback(body: FallbackEdit, request: Request):
        return success(request, operation(store.save_fallback, body))

    @router.delete('/fallback/rests/{provider_id}')
    def lift_fallback_rest(provider_id: str, request: Request):
        return success(request, store.lift_fallback_rest(provider_id))

    @router.put('/providers')
    def save_provider(body: ProviderEdit, request: Request):
        return success(request, operation(store.save_provider, body))

    @router.delete('/providers/{provider_id}')
    def delete_provider(provider_id: str, body: Revision, request: Request):
        return success(request, operation(store.delete_provider, provider_id, body.revision))

    from personai.admin import experience as admin_experience

    @router.post('/providers/check')
    def check_provider(body: ProviderCheck, request: Request):
        return success(request, sanitizer(operation(admin_experience.check_provider, body)))

    @router.get('/memories/sessions')
    def recall_sessions(request: Request):
        return success(request, sanitizer(admin_experience.recall_sessions()))

    @router.post('/memories/preview')
    def recall_preview(body: RecallPreview, request: Request):
        return success(request, sanitizer(operation(admin_experience.preview_recall, body.sessionId, body.query)))

    @router.get('/memories/source/{turn_id}')
    def memory_source(turn_id: str, request: Request):
        return success(request, sanitizer(operation(admin_experience.memory_source, turn_id)))

    # Routes for installed plugin packages' own data (decision 0014). The
    # plugin service registers them when it loads the packages.
    from personai.plugins import package_hooks
    from personai.services.plugin_host_service import get_application_plugins
    get_application_plugins()
    for routes in package_hooks.all_routes():
        routes.register(router, success, operation)
    from personai.admin.live2d import register as register_live2d
    register_live2d(router, success, operation)

    from personai.admin.management import register
    register(router, success, operation, sanitizer)
    from personai.admin.backup import register as register_backup
    register_backup(router, success, operation)

    from personai.admin.deliveries import register as register_deliveries
    register_deliveries(router, success, sanitizer)

    app.include_router(router)
