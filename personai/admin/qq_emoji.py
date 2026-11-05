"""Authenticated administration of the managed QQ emoji library."""
import threading

from fastapi import Request, Response
from pydantic import Field, StrictBool
from starlette.concurrency import run_in_threadpool
from personai.admin.api import Revision
from personai.admin.store import EditConflict
from personai.channels import qq_emoji


class EmojiEdit(Revision):
    name: str = Field(min_length=1, max_length=80)
    emotions: list[str] = Field(min_length=1, max_length=8)
    tags: list[str] = Field(default_factory=list, max_length=12)
    enabled: StrictBool = True
    description: str | None = Field(default=None, max_length=160)


def register(router, success, operation):
    from personai.admin.management import Jobs
    from personai.services.qq_emoji_sync import current_source, sync_favorites
    jobs = Jobs()
    sync_lock = threading.Lock()
    latest = {'id': ''}
    classification_jobs = Jobs()
    classification_lock = threading.Lock()
    classification_latest = {'id': '', 'model': None}

    @router.get('/qq/emojis/sync')
    def sync_status(request: Request):
        with sync_lock:
            job = jobs.get(latest['id']) if latest['id'] else None
        return success(request, {'job': job})

    @router.post('/qq/emojis/sync')
    def start_sync(request: Request):
        with sync_lock:
            if latest['id']:
                job = jobs.get(latest['id'])
                if job['state'] == 'running':
                    return success(request, job)
            source = operation(current_source)
            job = operation(jobs.start, lambda stop: sync_favorites(source, stop), lambda value: value)
            latest['id'] = job['id']
        return success(request, job)

    @router.post('/qq/emojis/sync/{job_id}/cancel')
    def cancel_sync(job_id: str, request: Request):
        return success(request, operation(jobs.cancel, job_id))

    @router.get('/qq/emojis/status')
    def emoji_status(request: Request):
        from personai.channels.qq_channel import load_qq_settings, QQStore
        from personai.services.plugin_host_service import get_application_plugins
        settings = load_qq_settings(with_token=False)
        catalog = operation(qq_emoji.snapshot)
        enabled = [item for item in catalog['items'] if item['enabled']]
        return success(request, {
            'channelEnabled': settings.enabled, 'sendingEnabled': settings.emoji_enabled,
            'groupAllowed': 'send_emoji' in settings.group_tools and bool(settings.group_ids),
            'friendAllowed': 'send_emoji' in settings.friend_tools and bool(settings.friend_ids),
            'atOnly': settings.group_at_only,
            'connection': get_application_plugins().qq_status(), 'enabledCount': len(enabled),
            'emotions': {label: sum(key in item['emotions'] for item in enabled) for key, label in qq_emoji.EMOTIONS.items()},
            'recent': operation(QQStore().emoji_deliveries, settings.bot_id)})

    @router.get('/qq/emojis/classify')
    def classification_status(request: Request):
        from personai.services.qq_emoji_classification import availability, MAX_BATCH
        with classification_lock:
            job = classification_jobs.get(classification_latest['id']) if classification_latest['id'] else None
            selected_model = classification_latest['model'] if job and job['state'] == 'running' else None
        return success(request, {'job': job, 'model': selected_model or operation(availability), 'maxBatch': MAX_BATCH})

    @router.post('/qq/emojis/classify')
    def start_classification(request: Request):
        from personai.services.qq_emoji_classification import model_config, classify
        with classification_lock:
            if classification_latest['id']:
                job = classification_jobs.get(classification_latest['id'])
                if job['state'] == 'running':
                    return success(request, job)
            def prepare():
                candidates = qq_emoji.classification_candidates()
                if not candidates:
                    raise ValueError('没有待分类的已启用表情。')
                return candidates, model_config()
            candidates, config = operation(prepare)
            job = operation(classification_jobs.start, lambda stop: classify(config, candidates, stop), lambda value: value)
            classification_latest.update(id=job['id'], model={'available': True, 'model': config.model, 'provider': config.provider_name, 'reason': ''})
        return success(request, job)

    @router.post('/qq/emojis/classify/{job_id}/cancel')
    def cancel_classification(job_id: str, request: Request):
        return success(request, operation(classification_jobs.cancel, job_id))

    def invoke(function, *args, **kwargs):
        try:
            return function(*args, **kwargs)
        except qq_emoji.EmojiConflict as exc:
            raise EditConflict(str(exc)) from None

    @router.get('/qq/emojis')
    def catalog(request: Request):
        return success(request, operation(qq_emoji.snapshot))

    @router.post('/qq/emojis/import')
    async def import_emoji(request: Request, name: str = ''):
        # request_guard admits this one authenticated route up to MAX_IMPORT_BYTES.
        payload = await request.body()
        result = await run_in_threadpool(operation, qq_emoji.import_image, payload, name[:240])
        return success(request, result)

    @router.get('/qq/emojis/{asset_id}/image')
    def preview(asset_id: str):
        return Response(operation(qq_emoji.preview, asset_id), media_type='image/png',
                        headers={'Cache-Control': 'no-store'})

    @router.patch('/qq/emojis/{asset_id}')
    def edit_emoji(asset_id: str, body: EmojiEdit, request: Request):
        result = operation(invoke, qq_emoji.update, asset_id, body.revision,
                           name=body.name, emotions=body.emotions, tags=body.tags, enabled=body.enabled, description=body.description)
        return success(request, result)

    @router.delete('/qq/emojis/{asset_id}')
    def delete_emoji(asset_id: str, body: Revision, request: Request):
        return success(request, operation(invoke, qq_emoji.remove, asset_id, body.revision))
