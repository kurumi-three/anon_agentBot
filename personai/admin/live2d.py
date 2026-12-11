"""Authenticated Live2D model library: import, switch and reset the pet's model."""
import asyncio
from pathlib import Path
import tempfile

from typing import Optional

from fastapi import Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from personai.common.companion_control import (
    clear_companion_capabilities,
    dispatch_companion_command,
    publish_companion_capabilities,
)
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


class CompanionCapabilitiesBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    available: bool = True
    live2d: bool = False
    model_name: str = Field(default='', max_length=200)
    emotions: list[str] = Field(default_factory=list, max_length=64)
    expressions: list[str] = Field(default_factory=list, max_length=128)
    toggles: list[str] = Field(default_factory=list, max_length=128)
    active_toggles: list[str] = Field(default_factory=list, max_length=128)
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

    @router.get('/appearance/live2d/active')
    def active_model(request: Request):
        return success(request, operation(live2d_library.active_model_descriptor))

    @router.get('/appearance/live2d/desktop-state')
    def desktop_state(request: Request, ignore_pid: Optional[int] = None):
        import os

        from personai.platform_adapter import desktop as desktop_adapter

        ignore = {os.getpid()}
        if isinstance(ignore_pid, int) and ignore_pid > 0:
            ignore.add(ignore_pid)
        return success(request, {'fullscreen': desktop_adapter.is_foreground_fullscreen(ignore_pids=ignore)})

    @router.post('/appearance/live2d/capabilities')
    def report_capabilities(body: CompanionCapabilitiesBody, request: Request):
        if not body.available:
            clear_companion_capabilities()
        else:
            payload = {k: v for k, v in body.model_dump().items() if v is not None}
            publish_companion_capabilities(payload)
        return success(request, operation(live2d_library.active_model_descriptor))

    @router.get('/appearance/live2d/assets/{asset_key}/{file_path:path}')
    def model_asset(asset_key: str, file_path: str):
        from personai.agent.api import ApiProblem

        try:
            target = live2d_library.resolve_selected_model_file(asset_key, file_path)
        except PermissionError as exc:
            raise ApiProblem(403, 'forbidden', str(exc)) from None
        except FileNotFoundError as exc:
            raise ApiProblem(404, 'not_found', str(exc)) from None
        return FileResponse(target, headers={'Cache-Control': 'no-cache'})
