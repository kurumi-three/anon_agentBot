"""Local authenticated delivery review. File IO runs on FastAPI worker threads."""
from typing import Literal
from fastapi import Request
from pydantic import Field
from personai.admin.api import Input
from personai.agent import delivery


class Output(Input):
    kind: Literal['file', 'assessment']
    id: str = Field(min_length=1, max_length=120)


class Manifest(Input):
    title: str = Field(min_length=1, max_length=160)
    outputs: list[Output] = Field(min_length=1, max_length=20)


class Review(Input):
    revision: int = Field(ge=1)
    decision: Literal['check', 'accept', 'reject'] = 'check'
    note: str = Field(default='', max_length=1500)


def register(router, success, sanitizer):
    from personai.agent.api import ApiProblem
    def operation(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except delivery.Conflict as exc:
            raise ApiProblem(409, 'edit_conflict', str(exc)) from None
        except ValueError as exc:
            raise ApiProblem(422, 'invalid_request', str(exc)) from None

    @router.get('/deliveries')
    def overview(request: Request):
        return success(request, sanitizer({'sessions': delivery.overview(), 'states': delivery.STATES}))

    @router.get('/deliveries/{session_id}')
    def session(session_id: str, request: Request):
        return success(request, sanitizer({'outputs': operation(delivery.outputs, session_id), 'manifests': delivery.list_for_session(session_id)}))

    @router.post('/deliveries/{session_id}')
    def create(session_id: str, body: Manifest, request: Request):
        return success(request, sanitizer(operation(delivery.create, session_id, body.title, [v.model_dump() for v in body.outputs])))

    @router.get('/deliveries/{session_id}/{delivery_id}')
    def detail(session_id: str, delivery_id: str, request: Request):
        return success(request, sanitizer(operation(delivery.get, session_id, delivery_id)))

    @router.get('/deliveries/{session_id}/{delivery_id}/preview/{index}')
    def preview(session_id: str, delivery_id: str, index: int, request: Request):
        return success(request, sanitizer(operation(delivery.preview, session_id, delivery_id, index)))

    @router.post('/deliveries/{session_id}/{delivery_id}/review')
    def review(session_id: str, delivery_id: str, body: Review, request: Request):
        return success(request, sanitizer(operation(delivery.review, session_id, delivery_id, revision=body.revision, decision=body.decision, note=body.note)))
