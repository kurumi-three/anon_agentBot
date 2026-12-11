"""Authenticated backup upload, preflight, and restart-time restore controls."""
import asyncio
from pathlib import Path
import tempfile

from fastapi import Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, StrictBool

from personai.backups import restore
from personai.backups.archive import MAX_UPLOAD


class Confirmation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    confirmed: StrictBool


def register(router, success, operation):
    @router.get('/restore')
    def restore_status(request: Request):
        return success(request, operation(restore.status))

    @router.post('/restore/preview')
    async def preview(request: Request):
        from personai.agent.api import ApiProblem
        total = 0
        with tempfile.TemporaryDirectory(prefix='personai-restore-upload-') as directory:
            path = Path(directory) / 'backup.zip'
            with path.open('wb') as stream:
                async for chunk in request.stream():
                    total += len(chunk)
                    if total > MAX_UPLOAD:
                        raise ApiProblem(413, 'backup_too_large', '备份压缩包不能超过 256 MB')
                    await asyncio.to_thread(stream.write, chunk)
            result = await asyncio.to_thread(operation, restore.preview, path)
        return success(request, result)

    @router.post('/restore/{identifier}/schedule')
    def schedule(identifier: str, body: Confirmation, request: Request):
        return success(request, operation(restore.schedule, identifier, body.confirmed))

    @router.delete('/restore/{identifier}')
    def cancel(identifier: str, request: Request):
        return success(request, operation(restore.cancel, identifier))

    @router.get('/restore/rollback/download')
    def rollback_download():
        path = operation(restore.rollback_archive)
        return FileResponse(path, filename=path.name, media_type='application/zip',
                            headers={'Cache-Control': 'no-store'})

    @router.get('/diagnostics/bundle')
    def diagnostics_bundle():
        from personai.admin.support_bundle import build_support_bundle
        filename, data = operation(build_support_bundle)
        return Response(
            content=data,
            media_type='application/zip',
            headers={
                'Content-Disposition': f'attachment; filename="{filename}"',
                'Cache-Control': 'no-store',
            },
        )
