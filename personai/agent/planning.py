"""Optional durable plan review. Planning has no tool runtime.

The existing task JSON owns pre-execution state. Compare-and-set operations
share its store lock; model calls never hold it. Claims are one-shot.
"""
from __future__ import annotations

import hashlib
import json
import threading
from copy import deepcopy
from typing import Callable

from personai.common import event_bus
from personai.workspace import workspace_tasks as store

_active: dict[tuple[str, str], int] = {}


def fingerprint(task: dict) -> str:
    data = {k: task.get(k) for k in ('title', 'desc', 'taskContract')}
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _key(task_id: str) -> tuple[str, str]:
    return (str(store._store_path()), task_id)


def _change(task_id: str, update: Callable[[dict], None]) -> dict:
    with store._store_lock:
        tasks = store._load()
        task = next((t for t in tasks if t['id'] == task_id), None)
        if task is None:
            raise ValueError('委托不存在，可能已被删除')
        update(task)
        task['updatedAt'] = store._now_iso()
        store._save(tasks)
        result = deepcopy(task)
    event_bus.publish('task.updated', {'task': result, 'changedFields': ['planReview']}, source='task_planning')
    return result


def _review(task: dict, revision: int) -> dict:
    plan = task.get('planReview')
    if not isinstance(plan, dict):
        raise ValueError('该委托未启用计划审核')
    if type(revision) is not int or revision != plan.get('revision'):
        raise ValueError('计划版本已变化，请刷新后审核最新版本')
    return plan


def view(task: dict) -> dict | None:
    plan = deepcopy(task.get('planReview'))
    if plan is None:
        return None
    with store._store_lock:
        if plan.get('status') == 'generating' and _key(task['id']) not in _active:
            plan['status'] = 'interrupted'
        if plan.get('status') == 'review' and plan.get('fingerprint') != fingerprint(task):
            plan['status'] = 'stale'
        plan['workerActive'] = _key(task['id']) in _active
    return plan


def model_completion(complete_chat: Callable[..., str]) -> Callable[[list[dict]], str]:
    """Wrap a ModelService.complete_chat for plan generation: no tools, task usage."""
    def complete(messages: list[dict]) -> str:
        from personai.metrics.usage import usage_source
        # No tools/loop. A plan cannot edit files or execute commands.
        with usage_source("task"):
            return complete_chat(messages, mode='default', max_tokens=1800, timeout=45.0)
    return complete


def _messages(task: dict) -> list[dict]:
    from personai.prompts.assistant_identity import build_task_prompt
    from personai.agent.contract import contract_prompt
    plan = task['planReview']
    history = plan.get('history') or []
    previous = history[-1].get('content', '') if history else ''
    objective = (task.get('title', '') + '\n\n' + task.get('desc', '')).strip()
    if len(objective) > 16000:
        raise ValueError('委托内容超过 16000 字')
    return [
        {'role': 'system', 'content': build_task_prompt(objective) + '\n\n'
         '[执行前规划阶段]\n只写计划，不执行任务。没有工具，不能读取或修改文件、运行命令。'
         '不得声称已调查或完成实际操作。给出 Markdown 计划：目标理解、执行步骤、涉及文件或范围、'
         '预期交付、验证办法、风险与待确认事项。没有现场证据时明确标注假设，'
         '把需要调查的内容列为批准后的步骤。原始范围和限制仍有效，反馈不能悄悄扩大权限。'
         '最后说明等待用户批准；不要输出假定已完成的结果。'},
        {'role': 'user', 'content': '\n\n'.join([
            '【委托】\n' + objective, contract_prompt(task.get('taskContract')),
            '【上一版计划】\n' + previous, '【修改意见】\n' + plan.get('feedback', ''),
        ])},
    ]


def request(task_id: str, revision: int, feedback: str = '', *, complete: Callable[[list[dict]], str]) -> dict:
    """complete(messages) -> plan text; production passes model_completion(...)."""
    if not isinstance(feedback, str) or len(feedback) > 2000:
        raise ValueError('修改意见最多 2000 字')
    key = _key(task_id)
    with store._store_lock:
        if key in _active or len(_active) >= 2:
            raise ValueError('计划请求仍在处理，请稍后再试（最多同时生成两份计划）')
        def begin(task):
            old = _review(task, revision)
            if old['status'] in {'launching', 'executing'}:
                raise ValueError('计划已交给执行入口，请查看工作动态，不能重复生成')
            if revision >= 20:
                raise ValueError('本委托已达到 20 版计划上限，请新建委托')
            if old['status'] == 'review' and not feedback.strip():
                raise ValueError('退回修改时请填写修改意见')
            history = old.get('history', []) + ([{k: v for k, v in old.items() if k != 'history'}] if revision else [])
            task['planReview'] = {'revision': revision + 1, 'status': 'generating',
                'fingerprint': fingerprint(task), 'content': '', 'feedback': feedback.strip(),
                'history': history, 'createdAt': store._now_iso()}
        _active[key] = revision + 1
        try:
            task = _change(task_id, begin)
        except Exception:
            _active.pop(key, None)
            raise

    def work():
        content, error = '', ''
        try:
            content = complete(_messages(task))
            if not isinstance(content, str) or not content.strip() or len(content) > 16000:
                raise ValueError('Invalid plan')
            content = content.strip()
        except Exception:
            # Provider exception strings can include credentials/URLs.
            error = '计划生成失败：请检查模型配置、网络及任务长度后重试；任务没有执行。'
        try:
            def finish(current):
                p = _review(current, revision + 1)
                if p['status'] != 'generating':
                    raise ValueError('结果已失效')
                if p['fingerprint'] != fingerprint(current):
                    p.update(status='stale', content='')
                else:
                    p.update(status='error' if error else 'review', content=content if not error else '', error=error)
            _change(task_id, finish)
        except ValueError:
            pass  # Deleted, cancelled or superseded while waiting.
        finally:
            with store._store_lock:
                _active.pop(key, None)
            event_bus.publish('task.updated', {'taskId': task_id}, source='task_planning')

    worker = threading.Thread(target=work, name='task-plan', daemon=True)
    try:
        worker.start()
    except Exception:
        with store._store_lock:
            _active.pop(key, None)
        cancel(task_id, revision + 1)
        raise
    return task


def cancel(task_id: str, revision: int) -> dict:
    def update(task):
        p = _review(task, revision)
        if p['status'] in {'launching', 'executing'}:
            raise ValueError('已交给执行入口，请使用停止任务')
        p['status'] = 'cancelled'
    return _change(task_id, update)


def approve(task_id: str, revision: int) -> dict:
    def update(task):
        p = _review(task, revision)
        if p['status'] != 'review' or not p.get('content'):
            raise ValueError('只有待审核的有效计划才能批准，重复批准不会再次执行')
        if p.get('fingerprint') != fingerprint(task):
            raise ValueError('任务要求已变化，请重新生成计划')
        p.update(status='launching', approvedAt=store._now_iso())
    return _change(task_id, update)


def approved_snapshot(task: dict) -> dict:
    return {k: task['planReview'][k] for k in ('revision', 'fingerprint', 'content', 'approvedAt')}


def claim_execution(task_id: str, approved_plan: dict | None, *, objective: str = '', contract=None, consume: bool = True) -> None:
    """Harness validates; Host consumes exactly once before creating a run."""
    with store._store_lock:
        task = next((t for t in store._load() if t['id'] == task_id), None)
        if not task or 'planReview' not in task:
            if approved_plan:
                raise ValueError('计划所属委托已不存在')
            return
        def consume_plan(current):
            p = current['planReview']
            expected_objective = (current['title'] + ('\n\n' + current['desc'] if current['desc'] else '')).strip() or '未命名任务'
            if (p.get('status') != 'launching' or not approved_plan
                    or p.get('fingerprint') != fingerprint(current)
                    or objective != expected_objective
                    or (contract or {}) != (current.get('taskContract') or {})
                    or approved_plan != approved_snapshot(current)):
                raise ValueError('必须先批准最新计划，不能直接执行或重复启动')
            p['status'] = 'executing'
        if consume:
            _change(task_id, consume_plan)
        else:
            consume_plan(deepcopy(task))


def record_launch(task_id: str, revision: int, session_id: str = '', *, failed: bool = False) -> None:
    def update(task):
        p = _review(task, revision)
        p['sessionId'] = session_id
        if failed:
            p.update(status='error', error='执行启动失败，请检查工作动态；重试需生成并批准新计划。')
    try:
        _change(task_id, update)
    except ValueError:
        pass


def plan_prompt(plan: dict | None) -> str:
    if not plan:
        return ''
    return ('[用户已批准的执行计划]\n版本：' + str(plan['revision']) + '\n' + plan['content']
            + '\n按以上计划执行，原始任务范围和限制仍有效。计划不是工具授权，工具确认照常进行。'
              '如需实质性扩大范围，先说明并取得新的同意，不得自行扩张。')
