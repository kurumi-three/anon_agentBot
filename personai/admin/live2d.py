"""Authenticated Live2D model library: import, switch and reset the pet's model."""
import asyncio
from pathlib import Path
import tempfile

from typing import Optional

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from personai.common.companion_control import dispatch_companion_command
from personai.desktop import live2d_library


class ModelChoice(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(min_length=1, max_length=400)


class RenderToggleBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: bool


class StageControlBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Optional[str] = Field(default=None, max_length=40)
    emotion: Optional[str] = Field(default=None, max_length=40)
    expression: Optional[str] = Field(default=None, max_length=120)
    enable_toggles: Optional[list[str]] = None
    disable_toggles: Optional[list[str]] = None
    reset_toggles: Optional[bool] = None
    scale: Optional[float] = Field(default=None, ge=0.65, le=1.60)
    half_body_dock: Optional[bool] = None


def register(router, success, operation):
    @router.get('/appearance/live2d')
    def library(request: Request):
        return success(request, operation(live2d_library.snapshot))

    @router.post('/appearance/live2d/import')
    async def import_model(request: Request, activate: bool = False):
        # request_guard admits this route without buffering; the limit is enforced here.
        from personai.agent.api import ApiProblem
        total = 0
        with tempfile.TemporaryDirectory(prefix='personai-live2d-upload-') as directory:
            path = Path(directory) / 'model.zip'
            with path.open('wb') as stream:
                async for chunk in request.stream():
                    total += len(chunk)
                    if total > live2d_library.MAX_ARCHIVE_BYTES:
                        raise ApiProblem(413, 'request_too_large', 'Live2D 模型压缩包不能超过 512 MB')
                    await asyncio.to_thread(stream.write, chunk)
            if not total:
                raise ApiProblem(422, 'invalid_request', '请选择 Live2D 模型压缩包或文件夹。')
            result = await asyncio.to_thread(operation, live2d_library.import_archive, path, activate=activate)
        return success(request, result)

    @router.post('/appearance/live2d/select')
    def select(body: ModelChoice, request: Request):
        return success(request, operation(live2d_library.select, body.id))

    @router.post('/appearance/live2d/clear')
    def clear(request: Request):
        return success(request, operation(live2d_library.clear))

    @router.post('/appearance/live2d/render')
    def toggle_render(body: RenderToggleBody, request: Request):
        return success(request, operation(live2d_library.set_render_enabled, body.enabled))

    @router.post('/appearance/live2d/delete')
    def delete(body: ModelChoice, request: Request):
        return success(request, operation(live2d_library.remove, body.id))

    @router.post('/appearance/live2d/control')
    def control(body: StageControlBody, request: Request):
        payload = {k: v for k, v in body.model_dump().items() if v is not None}
        if payload:
            dispatch_companion_command(payload)
        return success(request, operation(live2d_library.snapshot))
