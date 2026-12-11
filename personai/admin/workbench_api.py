"""Authenticated HTTP routes backing the browser Workbench (`/app/`)."""
from __future__ import annotations

import re
from typing import Any, Callable

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from personai.admin.workbench import WorkbenchService, resolve_admin_page as page_target

_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+\-/=]{8,}")
_CREDENTIAL_RE = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|password|secret|authorization)"
    r"\s*[:=]\s*['\"]?[^\s,'\"}]{4,}"
)


class WorkbenchRpcInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: str = Field(min_length=1, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)


class WorkbenchUploadImageInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataUrl: str = Field(min_length=16, max_length=20_000_000)


def _redact_secrets(value: Any, secrets_list: tuple[str, ...]) -> Any:
    """Redact configured API tokens/keys in text without mutating message/image shapes."""
    if isinstance(value, dict):
        return {str(k): _redact_secrets(v, secrets_list) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_secrets(item, secrets_list) for item in value]
    if isinstance(value, tuple):
        return [_redact_secrets(item, secrets_list) for item in value]
    if isinstance(value, str):
        if value.startswith("data:image/"):
            return value
        text = value
        for secret in secrets_list:
            if secret:
                text = text.replace(secret, "[REDACTED]")
        text = _BEARER_RE.sub("Bearer [REDACTED]", text)
        return _CREDENTIAL_RE.sub(lambda m: f"{m.group(1)}=[REDACTED]", text)
    return value


def _str(params: dict[str, Any], key: str, default: str = "") -> str:
    val = params.get(key, default)
    return "" if val is None else str(val)


def _int(params: dict[str, Any], key: str, default: int = 0) -> int:
    val = params.get(key, default)
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _bool(params: dict[str, Any], key: str, default: bool = False) -> bool:
    val = params.get(key, default)
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in {"1", "true", "yes", "on"}
    return bool(val)


def _settings_url(params: dict[str, Any]) -> dict[str, Any]:
    page = _str(params, "page", "general") or "general"
    target = page_target(page)
    if target is None:
        return {"ok": False, "reason": "未知的设置页面"}
    return {"ok": True, "url": f"/admin/web-embed?page={target}"}


_DISPATCH: dict[str, Callable[[WorkbenchService, dict[str, Any]], Any]] = {
    "snapshot": lambda svc, _p: svc.snapshot(),
    "sessionReasoning": lambda svc, p: svc.session_reasoning(_str(p, "sessionId")),
    "setSessionReasoning": lambda svc, p: svc.set_session_reasoning(
        _str(p, "sessionId"), _str(p, "effort"), _int(p, "revision", -1)),
    "chatModels": lambda svc, _p: svc.chat_models(),
    "selectChatModel": lambda svc, p: svc.select_chat_model(_str(p, "providerId"), _str(p, "revision")),
    "openSettings": lambda _svc, p: _settings_url(p),
    "setTheme": lambda svc, p: svc.set_theme(_str(p, "presetId"), _str(p, "mode")),
    "removeKnowledge": lambda svc, p: svc.remove_knowledge(_str(p, "cardId")),
    "dashboardStats": lambda svc, p: svc.dashboard_stats(_int(p, "days", 14)),
    "usageStats": lambda svc, p: svc.usage_stats(_int(p, "days", 14)),
    "providerBalances": lambda svc, p: svc.provider_balances(_bool(p, "refresh", False)),
    "sessionDetail": lambda svc, p: svc.full_session_detail(_str(p, "sessionId")),
    "sessionUpdates": lambda svc, p: svc.session_updates(
        _str(p, "sessionId"), _int(p, "afterVersion", 0), _int(p, "limit", 200)
    ),
    "listSessions": lambda svc, p: svc.list_sessions(
        _str(p, "status"), _str(p, "kind"), _bool(p, "includeChildren", False), _int(p, "limit", 80)
    ),
    "deleteSession": lambda svc, p: svc.delete_session(_str(p, "sessionId")),
    "renameSession": lambda svc, p: svc.rename_session(_str(p, "sessionId"), _str(p, "title")),
    "archiveSession": lambda svc, p: svc.archive_session(_str(p, "sessionId"), _bool(p, "archived", True)),
    "cancelSession": lambda svc, p: svc.cancel_session(_str(p, "sessionId")),
    "retrySession": lambda svc, p: svc.retry_session(
        _str(p, "sessionId"), _str(p, "turnId"), _str(p, "clientSubmitId")
    ),
    "startChat": lambda svc, p: svc.start_chat(
        _str(p, "text"),
        _str(p, "root"),
        _str(p, "preset", "read-only"),
        p.get("attachments"),
        _str(p, "reasoningEffort", "default"),
    ),
    "continueSession": lambda svc, p: svc.continue_session(
        _str(p, "sessionId"),
        _str(p, "content"),
        _str(p, "clientSubmitId"),
        p.get("attachments"),
        _str(p, "delivery", "queue"),
    ),
    "updateQueuedInstruction": lambda svc, p: svc.update_queued_instruction(
        _str(p, "sessionId"), _str(p, "commandId"), _str(p, "action"), _str(p, "content")
    ),
    "respondInteraction": lambda svc, p: svc.respond_interaction(
        _str(p, "sessionId"),
        _str(p, "interactionId"),
        _str(p, "decision"),
        _str(p, "content"),
        _str(p, "clientSubmitId"),
    ),
    "appendDiscussionInstruction": lambda svc, p: svc.discussion_command(
        _str(p, "sessionId"),
        "append_instruction",
        content=_str(p, "content"),
        target=_str(p, "target", "coordinator"),
        client_submit_id=_str(p, "clientSubmitId"),
    ),
    "pauseDiscussion": lambda svc, p: svc.discussion_command(
        _str(p, "sessionId"), "pause", client_submit_id=_str(p, "clientSubmitId")
    ),
    "resumeDiscussion": lambda svc, p: svc.discussion_command(
        _str(p, "sessionId"), "resume", client_submit_id=_str(p, "clientSubmitId")
    ),
    "retryDiscussionAgent": lambda svc, p: svc.discussion_command(
        _str(p, "sessionId"),
        "retry_agent",
        agent_id=_str(p, "agentId"),
        client_submit_id=_str(p, "clientSubmitId"),
    ),
    "reconvergeDiscussion": lambda svc, p: svc.discussion_command(
        _str(p, "sessionId"), "reconverge", client_submit_id=_str(p, "clientSubmitId")
    ),
    "stopCommandJob": lambda svc, p: svc.stop_command_job(_str(p, "sessionId"), _str(p, "jobId")),
    "turnFileChanges": lambda svc, p: svc.turn_file_changes(
        _str(p, "sessionId"), _str(p, "turnId"), _int(p, "fileId", 0)),
    "undoTurnFiles": lambda svc, p: svc.undo_turn_files(_str(p, "sessionId"), _str(p, "turnId")),
    "turnDiagnostics": lambda svc, p: svc.turn_diagnostics(_str(p, "sessionId"), _str(p, "turnId")),
    "toolExecutions": lambda svc, p: svc.tool_executions(
        _str(p, "sessionId"), _int(p, "before", 0), _int(p, "limit", 40)
    ),
    "artifacts": lambda svc, p: svc.artifacts(
        _str(p, "sessionId"), _int(p, "before", 0), _int(p, "limit", 40)
    ),
    "artifactEvidence": lambda svc, p: svc.artifact_evidence(
        _str(p, "sessionId"), _str(p, "artifactId")
    ),
    "verifyArtifact": lambda svc, p: svc.verify_artifact(
        _str(p, "sessionId"), _str(p, "artifactId")
    ),
    "artifactContent": lambda svc, p: svc.artifact_content(
        _str(p, "sessionId"), _str(p, "artifactId")
    ),
    "openArtifact": lambda svc, p: svc.open_artifact(
        _str(p, "sessionId"), _str(p, "artifactId"), _str(p, "mode", "open")
    ),
    "messageImage": lambda svc, p: svc.message_image(
        _str(p, "sessionId"),
        _str(p, "messageId"),
        _str(p, "attachmentId"),
        _bool(p, "thumbnail", False),
    ),
    "sessionPermissions": lambda svc, p: svc.session_permissions(_str(p, "sessionId")),
    "setSessionPermissions": lambda svc, p: svc.set_session_permissions(
        _str(p, "sessionId"),
        _str(p, "preset"),
        _str(p, "approval"),
        _int(p, "revision", 0),
    ),
    "setSessionWorkspace": lambda svc, p: svc.set_session_workspace(
        _str(p, "sessionId"), _str(p, "path"), _int(p, "revision", 0)
    ),
    "slashCommands": lambda svc, p: svc.slash_commands(_str(p, "name")),
    "workspaceFiles": lambda svc, p: svc.workspace_files(
        _str(p, "root"), _str(p, "query"), _int(p, "limit", 30)
    ),
    "compactSession": lambda svc, p: svc.compact_session(
        _str(p, "sessionId"), _str(p, "focus")
    ),
    "workspaceInfo": lambda svc, _p: svc.workspace_info(),
    "setDefaultPermissionPreset": lambda svc, p: svc.set_default_permission_preset(_str(p, "preset")),
    "selectWorkspace": lambda svc, p: svc.select_workspace(_str(p, "path")),
    "createWorkspace": lambda svc, p: svc.create_workspace(
        _str(p, "name"), _str(p, "parentDir")
    ),
    "createTask": lambda svc, p: svc.create_task(_str(p, "title"), _str(p, "desc")),
    "createConfirmedTask": lambda svc, p: svc.create_confirmed_task(
        _str(p, "title"),
        _str(p, "desc"),
        p.get("contract") if isinstance(p.get("contract"), dict) else {},
        _str(p, "runtimeKind", "chat_api"),
        _str(p, "workspaceRoot"),
        _str(p, "filePreset", "read-only"),
    ),
    "createPlannedTask": lambda svc, p: svc.create_planned_task(
        _str(p, "title"),
        _str(p, "desc"),
        p.get("contract") if isinstance(p.get("contract"), dict) else {},
        _str(p, "runtimeKind", "chat_api"),
        _str(p, "workspaceRoot"),
        _str(p, "filePreset", "read-only"),
    ),
    "reviewTaskPlan": lambda svc, p: svc.review_task_plan(
        _str(p, "taskId"), _int(p, "revision", 0), _str(p, "action"), _str(p, "feedback")
    ),
    "startTask": lambda svc, p: svc.start_task(_str(p, "taskId")),
    "stopTask": lambda svc, p: svc.stop_task(_str(p, "taskId")),
    "removeTask": lambda svc, p: svc.remove_task(_str(p, "taskId")),
    "attachHelperToTask": lambda svc, p: svc.attach_helper_to_task(
        _str(p, "memberId"), _str(p, "taskId")
    ),
    "reworkRequest": lambda svc, p: svc.rework_request(_str(p, "sessionId"), _str(p, "note")),
    "createReworkTask": lambda svc, p: svc.create_rework_task(_str(p, "sessionId"), _str(p, "note")),
    "scheduledJobs": lambda svc, _p: svc.scheduled_jobs(),
    "saveScheduledJob": lambda svc, p: svc.save_scheduled_job(
        p.get("draft") if isinstance(p.get("draft"), dict) else {}
    ),
    "toggleScheduledJob": lambda svc, p: svc.toggle_scheduled_job(
        _str(p, "jobId"), _bool(p, "enabled", True)
    ),
    "removeScheduledJob": lambda svc, p: svc.remove_scheduled_job(_str(p, "jobId")),
    "runScheduledJobNow": lambda svc, p: svc.run_scheduled_job_now(_str(p, "jobId")),
    "companionLife": lambda svc, _p: svc.companion_life(),
    "triggerBiliSurfNow": lambda svc, _p: svc.trigger_bili_surf_now(),
    "enableAutoBiliSurf": lambda svc, p: svc.enable_auto_bili_surf(_int(p, "everyMinutes", 180)),
    "actCompanionComment": lambda svc, p: svc.act_companion_comment(
        _str(p, "commentId"), _str(p, "action")
    ),
    "deleteCompanionObservation": lambda svc, p: svc.delete_companion_observation(_str(p, "obsId")),
    "writeCompanionDiaryNow": lambda svc, _p: svc.write_companion_diary_now(),
    "companionStoryboard": lambda svc, p: svc.companion_storyboard(_str(p, "bvid")),
    "saveCompanionLifeSettings": lambda svc, p: svc.save_companion_life_settings(
        p.get("settings") if isinstance(p.get("settings"), dict) else p
    ),
}


def register_workbench_routes(
    app,
    *,
    require_auth,
    host=None,
    redact_values_fn: Callable[[], tuple[str, ...]] = lambda: (),
) -> None:
    from personai.agent.api import ApiProblem, _request_id

    service = WorkbenchService(host=host)
    router = APIRouter(prefix="/api/v1/workbench", dependencies=[Depends(require_auth)])

    def _reply(request: Request, data: Any) -> JSONResponse:
        rid = _request_id(request)
        response = JSONResponse(
            {"ok": True, "data": _redact_secrets(data, redact_values_fn()), "requestId": rid},
            status_code=200,
        )
        response.headers["X-Request-ID"] = rid
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @router.get("/pet-status")
    def pet_status(request: Request):
        from personai.services.companion_life import pet_status_snapshot

        from personai.services.plugin_host_service import get_application_plugins

        return _reply(request, {**pet_status_snapshot(service.host),
                                "health": get_application_plugins().health.snapshot()})

    @router.post("/rpc")
    def workbench_rpc(body: WorkbenchRpcInput, request: Request):
        handler = _DISPATCH.get(body.method)
        if handler is None:
            raise ApiProblem(404, "unknown_method", f"Unknown workbench method: {body.method}")
        return _reply(request, handler(service, body.params))

    @router.post("/upload-image")
    def workbench_upload_image(body: WorkbenchUploadImageInput, request: Request):
        return _reply(request, service.upload_image(body.dataUrl))

    app.include_router(router)
