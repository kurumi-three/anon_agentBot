"""Manual assessment entry, answers and review in the authenticated console."""
from typing import Literal
from fastapi import Request
from pydantic import Field
from personai.admin.api import Input
from personai.learning import assessments


class Revision(Input):
    revision: int = Field(ge=1)


class NewAssessment(Revision):
    node_id: str = Field(min_length=1, max_length=80)
    question: str = Field(min_length=1, max_length=2500)
    criteria: list[str] = Field(min_length=1, max_length=5)


class Answer(Revision):
    answer: str = Field(min_length=1, max_length=6000)


class CriterionResult(Input):
    criterion_index: int = Field(ge=0, le=4)
    result: Literal['met', 'partial', 'not_met']
    evidence_quote: str = Field(max_length=2000)
    reason: str = Field(min_length=1, max_length=1500)


class Grade(Revision):
    subject_revision: int = Field(ge=1)
    results: list[CriterionResult] = Field(min_length=1, max_length=5)
    summary: str = Field(min_length=1, max_length=1500)
    next_step: str = Field(min_length=1, max_length=1000)


def register(router, success, operation, sanitizer):
    def source(text='用户在管理页手动评估'):
        return {'kind': 'manual', 'user_text': text}

    @router.post('/learning/{subject_id}/assessments')
    def create(subject_id: str, body: NewAssessment, request: Request):
        return success(request, sanitizer(operation(assessments.create, subject_id, body.node_id,
            body.question, body.criteria, revision=body.revision, source=source('用户手动录入评估题'))))

    @router.get('/learning/{subject_id}/assessments/{assessment_id}')
    def get(subject_id: str, assessment_id: str, request: Request):
        return success(request, sanitizer(operation(assessments.get, subject_id, assessment_id)))

    @router.post('/learning/{subject_id}/assessments/{assessment_id}/answer')
    def submit(subject_id: str, assessment_id: str, body: Answer, request: Request):
        return success(request, sanitizer(operation(assessments.submit, subject_id, assessment_id,
            body.answer, revision=body.revision, source=source(body.answer))))

    @router.post('/learning/{subject_id}/assessments/{assessment_id}/grade')
    def grade(subject_id: str, assessment_id: str, body: Grade, request: Request):
        return success(request, sanitizer(operation(assessments.grade, subject_id, assessment_id,
            [item.model_dump() for item in body.results], body.summary, body.next_step,
            revision=body.revision, subject_revision=body.subject_revision, source=source())))

    @router.post('/learning/{subject_id}/assessments/{assessment_id}/cancel')
    def cancel(subject_id: str, assessment_id: str, body: Revision, request: Request):
        return success(request, sanitizer(operation(assessments.cancel, subject_id, assessment_id,
            revision=body.revision, source=source('用户取消未完成的评估'))))
