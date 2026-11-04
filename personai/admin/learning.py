"""Authenticated local management of learning records."""
from typing import Literal
from fastapi import Request
from pydantic import Field
from personai.admin.api import Input
from personai.learning import store
from personai.workspace import workspaces


class NewSubject(Input):
    title: str = Field(min_length=1, max_length=80)
    goal: str = Field(default='', max_length=1000)
    nodes: list[str] = Field(min_length=1, max_length=40)
    workspace_id: str = Field(default='', max_length=300)


class Revision(Input):
    revision: int = Field(ge=1)


class ProgressEdit(Revision):
    node_id: str = Field(min_length=1, max_length=80)
    status: Literal['not_started', 'learning', 'needs_review', 'learned']
    note: str = Field(min_length=1, max_length=1500)
    resolved_mistake_ids: list[str] = Field(default_factory=list, max_length=40)


class MisconceptionEdit(Revision):
    node_id: str = Field(min_length=1, max_length=80)
    topic: str = Field(min_length=1, max_length=120)
    misunderstanding: str = Field(min_length=1, max_length=1500)
    correction: str = Field(min_length=1, max_length=1500)
    follow_up: str = Field(min_length=1, max_length=1000)


def register(router, success, sanitizer):
    from personai.agent.api import ApiProblem

    def operation(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except store.Conflict as exc:
            raise ApiProblem(409, 'edit_conflict', str(exc)) from None
        except ValueError as exc:
            raise ApiProblem(422, 'invalid_request', str(exc)) from None

    from personai.admin.learning_assessments import register as register_assessments
    register_assessments(router, success, operation, sanitizer)

    def manual():
        return {'kind': 'manual', 'user_text': '用户在学习记录管理页手动提交'}

    @router.get('/learning')
    def overview(request: Request):
        spaces = workspaces.list_workspaces()
        names = {s['id']: s.get('name', s['id']) for s in spaces}
        subjects = store.list_subjects()
        for item in subjects:
            channel = {'desktop': '桌面', 'qq': 'QQ', 'task': '任务'}[item['channel']]
            item['scope_label'] = channel + ' · ' + (names.get(item['scope']) or item['scope'] or '默认空间')
        active = workspaces.get_active() or {}
        return success(request, sanitizer({'subjects': subjects, 'statuses': store.STATUSES,
            'spaces': [{'id': '', 'name': '默认空间'}] + [{'id': s['id'], 'name': s.get('name', s['id'])} for s in spaces],
            'active_space': active.get('id', '')}))

    @router.post('/learning')
    def create(body: NewSubject, request: Request):
        if body.workspace_id and not any(s['id'] == body.workspace_id for s in workspaces.list_workspaces()):
            raise ApiProblem(422, 'invalid_request', '空间已不存在，请刷新后重试')
        return success(request, sanitizer(operation(store.create_subject, ('desktop', body.workspace_id),
            body.title, body.goal, body.nodes, source=manual())))

    @router.get('/learning/{subject_id}')
    def detail(subject_id: str, request: Request):
        return success(request, sanitizer(operation(store.get_subject, subject_id)))

    @router.put('/learning/{subject_id}/progress')
    def progress(subject_id: str, body: ProgressEdit, request: Request):
        return success(request, sanitizer(operation(store.update_node, subject_id, body.node_id, body.status,
            body.note, revision=body.revision, source=manual(), resolved_ids=body.resolved_mistake_ids)))

    @router.post('/learning/{subject_id}/mistakes')
    def mistake(subject_id: str, body: MisconceptionEdit, request: Request):
        return success(request, sanitizer(operation(store.record_misconception, subject_id, body.node_id,
            body.topic, body.misunderstanding, body.correction, body.follow_up,
            revision=body.revision, source=manual())))

    @router.delete('/learning/{subject_id}')
    def delete(subject_id: str, body: Revision, request: Request):
        operation(store.delete_subject, subject_id, body.revision)
        return success(request, {'deleted': True})
