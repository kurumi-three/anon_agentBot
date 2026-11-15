"""Assessment tools reuse scoped Host context and normal write confirmations."""
from personai.tools.capabilities import ToolCapabilities
import json
from personai.tools.types import ToolResult, ToolSpec
from personai.tools.policy import load_tools_config
from . import context, assessments


def for_model(record):
    return {k: record[k] for k in ('id', 'subject_id', 'node_id', 'question', 'criteria', 'status', 'answer',
            'results', 'verdict', 'summary', 'next_step', 'revision', 'subject_revision')} | {
        'evaluation_source': record['grade_source'].get('kind', '')}


def execute(operation, args):
    try:
        if not load_tools_config().enabled:
            raise ValueError('工具总开关已关闭')
        scope = context.current()['scope']
        sid, aid = args.get('subject_id'), args.get('assessment_id')
        if operation == 'get':
            result = assessments.get(sid, aid, scope)
        elif operation == 'create':
            result = assessments.create(sid, args.get('node_id'), args.get('question'), args.get('criteria'),
                        scope=scope, revision=args.get('revision'), source=context.source())
        elif operation == 'submit':
            source = context.answer_source()
            result = assessments.submit(sid, aid, source['user_text'], scope=scope,
                        revision=args.get('revision'), source=source)
        elif operation == 'grade':
            result = assessments.grade(sid, aid, args.get('results'), args.get('summary'), args.get('next_step'),
                        scope=scope, revision=args.get('revision'), subject_revision=args.get('subject_revision'), source=context.source())
        elif operation == 'cancel':
            result = assessments.cancel(sid, aid, scope=scope, revision=args.get('revision'), source=context.source())
        else:
            raise ValueError('未知评估操作')
        return ToolResult(True, json.dumps(for_model(result), ensure_ascii=False))
    except (ValueError, TypeError) as exc:
        return ToolResult(False, '', str(exc))


def register_assessment_tools(registry):
    string = {'type': 'string'}
    revision = {'type': 'integer', 'minimum': 1}
    identity = {'subject_id': string, 'assessment_id': string}
    result_schema = {'type': 'object', 'properties': {
        'criterion_index': {'type': 'integer', 'minimum': 0, 'maximum': 4},
        'result': {'type': 'string', 'enum': list(assessments.RESULTS)}, 'evidence_quote': string, 'reason': string},
        'required': ['criterion_index', 'result', 'evidence_quote', 'reason'], 'additionalProperties': False}
    definitions = [
        ('create_learning_assessment', 'create', '为知识点保存一题及 1—5 个固定判分要点。revision 为科目版本；每个节点仅允许一个未完成评估。',
         {'subject_id': string, 'node_id': string, 'revision': revision, 'question': string,
          'criteria': {'type': 'array', 'items': string, 'minItems': 1, 'maxItems': 5}},
         ['subject_id', 'node_id', 'revision', 'question', 'criteria'], True),
        ('get_learning_assessment', 'get', '读取评估题目、固定要点、作答、结果及评估/科目版本。assessment_id 来自学习进度中的评估列表。', identity, list(identity), False),
        ('submit_learning_answer', 'submit', '将用户当前轮次原文保存为作答，不接受 answer 参数。revision 为评估版本；来源早于题目或与出题同轮时拒绝提交。',
         {**identity, 'revision': revision}, [*identity, 'revision'], True),
        ('grade_learning_assessment', 'grade', '保存每项 criteria 的结果、引用和理由，服务端汇总结论。criterion_index 从 0 开始且必须覆盖全部要点；引用须为已存作答的子串，not_met 时可为空。revision 为评估版本，subject_revision 为科目版本。',
         {**identity, 'revision': revision, 'subject_revision': revision,
          'results': {'type': 'array', 'items': result_schema, 'minItems': 1, 'maxItems': 5}, 'summary': string, 'next_step': string},
         [*identity, 'revision', 'subject_revision', 'results', 'summary', 'next_step'], True),
        ('cancel_learning_assessment', 'cancel', '取消待作答或待评估的记录，保留题目与已存答案；已完成评估不可取消。',
         {**identity, 'revision': revision}, [*identity, 'revision'], True),
    ]
    for name, operation, description, properties, required, confirm in definitions:
        registry.register(ToolSpec(capabilities=ToolCapabilities(data=('learning.write' if confirm else 'learning.read',)), name=name, description=description,
            parameters={'type': 'object', 'properties': properties, 'required': required, 'additionalProperties': False},
            handler=lambda args, op=operation: execute(op, args), requires_confirmation=confirm,
            risk='medium' if confirm else 'low', deferred=True))
