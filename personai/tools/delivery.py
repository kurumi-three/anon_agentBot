"""Tools declare actual delivery IDs; acceptance remains a user action."""
from personai.tools.capabilities import ToolCapabilities
import json
from personai.agent import delivery, tool_context
from personai.tools.policy import load_tools_config
from personai.tools.types import ToolSpec, ToolResult


def execute(operation, args):
    try:
        if not load_tools_config().enabled:
            raise ValueError('工具总开关已关闭')
        sid, tid = tool_context.current()
        if operation == 'list':
            outputs = delivery.outputs(sid)
            result = {'outputs': outputs[:50], 'more_outputs': len(outputs) > 50,
                'manifests': [{k: row[k] for k in ('id', 'title', 'status', 'revision', 'stale')}
                              for row in delivery.list_for_session(sid)[:10]]}
        else:
            result = delivery.create(sid, args.get('title'), args.get('outputs'), turn_id=tid)
        return ToolResult(True, json.dumps(result, ensure_ascii=False))
    except (ValueError, TypeError) as exc:
        return ToolResult(False, '', str(exc))


def register_delivery_tools(registry):
    registry.register(ToolSpec(capabilities=ToolCapabilities(data=('delivery.read',)), name='list_delivery_outputs', description='列出当前会话真实生成的文件收据、已完成学习评估和既有交付清单；返回的 ID 可用于提交清单。',
        parameters={'type': 'object', 'properties': {}, 'additionalProperties': False}, handler=lambda args: execute('list', args), deferred=True))
    registry.register(ToolSpec(capabilities=ToolCapabilities(data=('delivery.write',)), name='submit_delivery_manifest', description='把本会话已生成成果组织为交付清单。只接受真实输出 ID；不接受自报文件路径、哈希或校验结果。提交后等待本轮结束及用户校验验收，不代表任务完成。',
        parameters={'type': 'object', 'properties': {'title': {'type': 'string'}, 'outputs': {'type': 'array', 'minItems': 1, 'maxItems': 20,
            'items': {'type': 'object', 'properties': {'kind': {'type': 'string', 'enum': ['file', 'assessment']}, 'id': {'type': 'string'}},
                      'required': ['kind', 'id'], 'additionalProperties': False}}}, 'required': ['title', 'outputs'], 'additionalProperties': False},
        handler=lambda args: execute('create', args), requires_confirmation=True, risk='medium', deferred=True))
