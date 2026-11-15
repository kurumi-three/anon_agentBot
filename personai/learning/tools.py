"""Explicit learning tools; writes use the existing Host confirmation flow."""
from personai.tools.capabilities import ToolCapabilities
import json
from personai.tools.types import ToolResult, ToolSpec
from personai.tools.policy import load_tools_config
from . import store, context


def execute(operation, args):
    try:
        if not load_tools_config().enabled:
            raise ValueError('工具总开关已关闭')
        scope = context.current()['scope']
        if operation == 'workflow':
            from .workflow import read_section
            result = {'skill': 'learning-system', 'section': args.get('section', 'overview'),
                      'content': read_section(args.get('section', 'overview'))}
        elif operation == 'get':
            sid = args.get('subject_id')
            if sid:
                result = context.summary(store.get_subject(sid, scope))
            else:
                rows = store.list_subjects(scope)
                result = {'subjects': [{k: r[k] for k in ('id', 'title', 'goal', 'revision', 'counts', 'open_mistakes')} for r in rows]}
                if len(rows) == 1:
                    result = context.summary(store.get_subject(rows[0]['id'], scope))
        elif operation == 'create':
            result = context.summary(store.create_subject(scope, args.get('title'), args.get('goal', ''),
                                     args.get('nodes'), source=context.source()))
        elif operation == 'progress':
            result = context.summary(store.update_node(args.get('subject_id'), args.get('node_id'),
                args.get('status'), args.get('note'), scope=scope, revision=args.get('revision'),
                source=context.source(), resolved_ids=args.get('resolved_mistake_ids', [])))
        elif operation == 'mistake':
            result = context.summary(store.record_misconception(args.get('subject_id'), args.get('node_id'),
                args.get('topic'), args.get('misunderstanding'), args.get('correction'), args.get('follow_up'),
                scope=scope, revision=args.get('revision'), source=context.source()))
        else:
            raise ValueError('未知学习操作')
        return ToolResult(True, json.dumps(result, ensure_ascii=False))
    except (ValueError, TypeError) as exc:
        return ToolResult(False, '', str(exc))


def register_learning_tools(registry):
    string = {'type': 'string'}
    identity = {'subject_id': string, 'node_id': string, 'revision': {'type': 'integer', 'minimum': 1}}
    definitions = [
        ('read_learning_workflow', 'workflow', '读取项目的学习 Skill；section 可选 overview（入口）、planning、teaching、assessment、review、delivery。学习任务需要工作流程时读取相关章节。',
         {'section': string}, [], False),
        ('get_learning_progress', 'get', '读取当前会话范围的科目、进度、错因和评估列表。subject_id 留空列科目，指定则返回详情与版本。',
         {'subject_id': string}, [], False),
        ('create_learning_subject', 'create', '创建学习科目及有序知识点列表，返回科目 ID 和版本。写入使用现有确认流程。',
         {'title': string, 'goal': string, 'nodes': {'type': 'array', 'items': string, 'minItems': 1, 'maxItems': 40}}, ['title', 'nodes'], True),
        ('record_learning_progress', 'progress', '更新知识点状态、说明和已解决错因。revision 为科目版本；learned 表示已学过。resolved_mistake_ids 仅接受当前知识点的条目。',
         {**identity, 'status': {'type': 'string', 'enum': list(store.STATUSES)}, 'note': string,
          'resolved_mistake_ids': {'type': 'array', 'items': string, 'maxItems': 40}}, [*identity, 'status', 'note'], True),
        ('record_learning_mistake', 'mistake', '保存错因主题、原有理解、纠正说明和后续练习；同节点同主题更新原条目。写入后知识点标记为 needs_review。',
         {**identity, 'topic': string, 'misunderstanding': string, 'correction': string, 'follow_up': string},
         [*identity, 'topic', 'misunderstanding', 'correction', 'follow_up'], True),
    ]
    for name, operation, description, properties, required, confirm in definitions:
        # 0015: learning tools are rarely used in ordinary chat, so they are
        # listed by name only until the model activates them.
        registry.register(ToolSpec(capabilities=ToolCapabilities(data=('learning.write' if confirm else 'learning.read',)), name=name, description=description,
            parameters={'type': 'object', 'properties': properties, 'required': required, 'additionalProperties': False},
            handler=lambda args, operation=operation: execute(operation, args), requires_confirmation=confirm,
            risk='medium' if confirm else 'low', deferred=True))
    from .assessment_tools import register_assessment_tools
    register_assessment_tools(registry)
