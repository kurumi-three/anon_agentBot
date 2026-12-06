"""Wire adapters; the rest of the application uses Chat Completions messages."""
from __future__ import annotations

from copy import deepcopy
import json
import re

PROTOCOLS = ('openai', 'openai-responses', 'anthropic')


class ProviderHTTPError(RuntimeError):
    """HTTP failure with a safe diagnostic; never persist upstream HTML or credentials."""
    def __init__(self, status_code: int, body: str = ''):
        self.status_code = status_code
        # Decision 0018: a 400/422 naming the key, balance or model may go to a
        # fallback provider. Only the verdict is kept, not the body.
        from personai.providers.fallback import account_problem
        self.account_problem = status_code in (400, 422) and account_problem(body)
        if status_code == 530 and '1033' in body and 'cloudflare' in body.lower():
            detail = '模型线路的 Cloudflare Tunnel 暂不可用（1033），请稍后重试或切换线路。'
        elif status_code >= 500:
            detail = '模型服务或网关暂不可用，请稍后重试或切换线路。'
        elif status_code in (401, 403):
            detail = '模型接口鉴权失败，请检查 API Key 和权限。'
        elif status_code == 429:
            detail = '模型接口限流或额度不足，请稍后重试并检查额度。'
        elif status_code == 404:
            detail = '模型或接口不存在，请检查模型名称和 Base URL。'
        elif 'system message must be at the beginning' in body.lower():
            detail = '模型接口要求系统指令位于消息开头。'
        else:
            detail = '模型接口拒绝请求，请检查模型、协议与请求参数。'
        super().__init__(f'Provider request failed: {status_code}；{detail}')


class ProviderResponseError(RuntimeError):
    """Safe diagnostic category; contains no upstream body or credentials."""
    def __init__(self, code):
        self.code = code
        super().__init__(f'Provider response: {code}')


def validate_protocol(value):
    if value not in PROTOCOLS:
        raise ValueError(f'Unsupported model protocol: {value}')
    return value


def request_headers(config):
    protocol = validate_protocol(config.protocol)
    headers = {'Content-Type': 'application/json'}
    if protocol == 'anthropic':
        headers['anthropic-version'] = '2023-06-01'
        if config.api_key:
            headers['x-api-key'] = config.api_key
    elif config.api_key:
        headers['Authorization'] = 'Bearer ' + config.api_key
    return headers


def _content_parts(content, protocol, role):
    if content is None:
        return []
    if isinstance(content, str):
        content = [{'type': 'text', 'text': content}] if content else []
    result = []
    for part in content:
        kind = part.get('type')
        if kind == 'text':
            text_type = 'text' if protocol == 'anthropic' else ('output_text' if role == 'assistant' else 'input_text')
            result.append({'type': text_type, 'text': part['text']})
        elif kind == 'image_url':
            image = part['image_url']
            url = image['url'] if isinstance(image, dict) else image
            if protocol == 'anthropic':
                match = re.fullmatch(r'data:(image/[a-zA-Z0-9.+-]+);base64,(.+)', url, re.DOTALL)
                source = ({'type': 'base64', 'media_type': match[1], 'data': match[2]} if match
                          else {'type': 'url', 'url': url})
                result.append({'type': 'image', 'source': source})
            else:
                result.append({'type': 'input_image', 'image_url': url,
                               'detail': image.get('detail', 'auto') if isinstance(image, dict) else 'auto'})
        else:
            raise ValueError(f'Unsupported message content: {kind}')
    return result


def _anthropic_messages(messages):
    system, output = [], []
    for message in messages:
        role = message['role']
        if role in ('system', 'developer'):
            system.extend(_content_parts(message.get('content'), 'anthropic', 'user'))
            continue
        if role == 'tool':
            role = 'user'
            parts = [{'type': 'tool_result', 'tool_use_id': message['tool_call_id'],
                      'content': message.get('content') or ''}]
        elif role == 'assistant' and '_anthropic_content' in message:
            parts = deepcopy(message['_anthropic_content'])
        else:
            parts = _content_parts(message.get('content'), 'anthropic', role)
            for call in message.get('tool_calls') or []:
                fn = call['function']
                args = fn['arguments']
                parts.append({'type': 'tool_use', 'id': call['id'], 'name': fn['name'],
                              'input': json.loads(args) if isinstance(args, str) else args})
        if not parts:
            continue
        if output and output[-1]['role'] == role:
            output[-1]['content'].extend(parts)
        else:
            output.append({'role': role, 'content': parts})
    return system, output


def _responses_input(messages):
    output = []
    for message in messages:
        role = message['role']
        if role == 'tool':
            output.append({'type': 'function_call_output', 'call_id': message['tool_call_id'],
                           'output': message.get('content') or ''})
            continue
        if role == 'assistant' and '_responses_output' in message:
            output.extend(deepcopy(message['_responses_output']))
            continue
        parts = _content_parts(message.get('content'), 'openai-responses', role)
        if parts:
            output.append({'role': role, 'content': parts})
        for call in message.get('tool_calls') or []:
            fn = call['function']
            output.append({'type': 'function_call', 'call_id': call['id'], 'name': fn['name'],
                           'arguments': fn['arguments'] if isinstance(fn['arguments'], str)
                           else json.dumps(fn['arguments'], ensure_ascii=False)})
    return output


def request_output_limit(protocol: str, max_tokens: int | None) -> int | None:
    """Output cap sent on the wire, including the required Anthropic default."""
    if max_tokens is not None and max_tokens > 0:
        return int(max_tokens)
    return 4096 if protocol == 'anthropic' else None


def build_request(config, messages, *, stream=False, max_tokens=None, tools=None, tool_choice=None):
    protocol = validate_protocol(config.protocol)
    effective_max = max_tokens if max_tokens is not None else getattr(config, 'max_tokens', None)
    output_limit = request_output_limit(protocol, effective_max)
    payload = {'model': config.model, 'stream': stream}
    if protocol == 'openai':
        suffix = '/chat/completions'
        payload.update(messages=[{k: v for k, v in m.items() if not k.startswith('_')} for m in messages],
                       temperature=config.temperature)
        if output_limit is not None:
            payload['max_tokens'] = output_limit
        if tools:
            payload['tools'] = tools
            if tool_choice is not None:
                payload['tool_choice'] = tool_choice
    elif protocol == 'anthropic':
        suffix = '/messages'
        system, converted = _anthropic_messages(messages)
        payload.update(messages=converted, max_tokens=output_limit)
        if system:
            payload['system'] = system
        if tools:
            payload['tools'] = [{'name': t['function']['name'],
                                 'description': t['function'].get('description', ''),
                                 'input_schema': t['function'].get('parameters', {'type': 'object'})} for t in tools]
            if isinstance(tool_choice, dict):
                payload['tool_choice'] = {'type': 'tool', 'name': tool_choice['function']['name']}
            elif tool_choice is not None:
                payload['tool_choice'] = {'type': 'any' if tool_choice == 'required' else tool_choice}
    else:
        suffix = '/responses'
        payload.update(input=_responses_input(messages), store=False, include=['reasoning.encrypted_content'])
        if output_limit is not None:
            payload['max_output_tokens'] = output_limit
        if tools:
            payload['tools'] = [{'type': 'function', **t['function'], 'strict': False} for t in tools]
            if isinstance(tool_choice, dict):
                payload['tool_choice'] = {'type': 'function', 'name': tool_choice['function']['name']}
            elif tool_choice is not None:
                payload['tool_choice'] = tool_choice
    from .reasoning import apply_parameters
    apply_parameters(payload, config, output_limit)
    return config.base_url.rstrip('/') + suffix, request_headers(config), payload


def response_usage(protocol, data):
    raw = data.get('usage')
    if protocol != 'openai-responses' or not isinstance(raw, dict):
        return raw
    return {'prompt_tokens': raw.get('input_tokens', 0), 'completion_tokens': raw.get('output_tokens', 0),
            'prompt_tokens_details': raw.get('input_tokens_details', {}),
            'completion_tokens_details': raw.get('output_tokens_details', {})}


def normalize_response(protocol, data):
    if not isinstance(data, dict):
        raise ProviderResponseError('invalid_response')
    if data.get('error') or data.get('type') == 'error':
        raise ProviderResponseError('upstream_error')
    expected = {'openai': 'choices', 'anthropic': 'content', 'openai-responses': 'output'}[protocol]
    if not isinstance(data.get(expected), list):
        other_shape = any(isinstance(data.get(key), list) for key in ('choices', 'content', 'output') if key != expected)
        # Responses failures may omit output; classify their status below.
        if not (protocol == 'openai-responses' and data.get('status') in ('failed', 'cancelled', 'incomplete')):
            raise ProviderResponseError('protocol_mismatch' if other_shape else 'invalid_response')
    if protocol == 'openai':
        return data
    if data.get('status') == 'incomplete':
        details = data.get('incomplete_details') or {}
        raise ProviderResponseError('output_limit' if details.get('reason') == 'max_output_tokens' else 'incomplete_response')
    if data.get('status') in ('failed', 'cancelled'):
        raise ProviderResponseError('upstream_error')
    content, calls, thinking = [], [], []
    message = {'role': 'assistant'}
    if protocol == 'anthropic':
        blocks = data.get('content') or []
        message['_anthropic_content'] = deepcopy(blocks)
        for item in blocks:
            if item.get('type') == 'text':
                content.append(item['text'])
            elif item.get('type') == 'thinking' and isinstance(item.get('thinking'), str):
                thinking.append(item['thinking'])
            elif item.get('type') == 'tool_use':
                calls.append({'id': item['id'], 'type': 'function', 'function': {
                    'name': item['name'], 'arguments': json.dumps(item['input'], ensure_ascii=False)}})
        reason = data.get('stop_reason', '')
        if calls and reason != 'tool_use':
            raise ProviderResponseError('output_limit' if reason == 'max_tokens' else 'incomplete_tool_calls')
    else:
        output = data.get('output') or []
        # Replay reasoning (including encrypted content) together with function calls.
        message['_responses_output'] = deepcopy(output)
        for item in output:
            if item.get('type') == 'message':
                content.extend(p['text'] for p in item.get('content', []) if p.get('type') == 'output_text')
            elif item.get('type') == 'reasoning':
                for summary_item in item.get('summary') or []:
                    if isinstance(summary_item, dict) and isinstance(summary_item.get('text'), str):
                        thinking.append(summary_item['text'])
            elif item.get('type') == 'function_call':
                calls.append({'id': item['call_id'], 'type': 'function', 'function': {
                    'name': item['name'], 'arguments': item['arguments']}})
        reason = 'tool_calls' if calls else 'stop'
    message.update(content=''.join(content), tool_calls=calls)
    if thinking:
        message['reasoning_content'] = ''.join(thinking) if protocol == 'anthropic' else '\n'.join(t for t in thinking if t)
    if not message['content'].strip() and not calls:
        if protocol == 'anthropic' and reason == 'max_tokens':
            raise ProviderResponseError('output_limit')
        if protocol == 'anthropic' and any(p.get('type') == 'thinking' for p in blocks):
            raise ProviderResponseError('reasoning_only')
    return {'choices': [{'message': message, 'finish_reason': reason}], 'usage': response_usage(protocol, data)}


def served_model(protocol, data):
    """The model the vendor's reply says answered, or ''.

    OpenAI's and Anthropic's replies carry it at the top; a Responses reply
    too, or under ``response`` in a stream event. A relay may answer with a
    model other than the one asked for; see personai.metrics.served_model.
    """
    if not isinstance(data, dict):
        return ''
    value = data.get('model')
    if not value and isinstance(data.get('response'), dict):
        value = data['response'].get('model')
    if not value and isinstance(data.get('message'), dict):
        value = data['message'].get('model')
    return str(value).strip()[:200] if isinstance(value, str) else ''


class StreamDecoder:
    """Decode text-only streaming calls; tool decisions use non-stream completions."""
    def __init__(self, protocol):
        self.protocol = protocol
        self.usage = None
        self.done = False
        self.served = ''
        self.reasoning_delta = ''
        self._reasoning: list[str] = []

    @property
    def reasoning_text(self) -> str:
        return ''.join(self._reasoning)

    def feed(self, obj):
        self.reasoning_delta = ''
        kind = obj.get('type', '')
        if kind in ('error', 'response.failed', 'response.incomplete') or obj.get('error'):
            raise RuntimeError('Provider stream reported an error or incomplete response')
        self.served = served_model(self.protocol, obj) or self.served
        if self.protocol == 'anthropic':
            if kind == 'message_start':
                self.usage = obj.get('message', {}).get('usage') or self.usage
            elif kind == 'message_delta':
                self.usage = {**(self.usage or {}), **(obj.get('usage') or {})}
            elif kind == 'message_stop':
                self.done = True
            elif kind == 'content_block_delta':
                delta = obj.get('delta') or {}
                if delta.get('type') == 'text_delta':
                    return delta.get('text', '')
                if delta.get('type') == 'thinking_delta':
                    thinking = delta.get('thinking', '')
                    if isinstance(thinking, str) and thinking:
                        self.reasoning_delta = thinking
                        self._reasoning.append(thinking)
        else:
            if kind == 'response.completed':
                self.usage = response_usage(self.protocol, obj.get('response', {}))
                self.done = True
            elif kind == 'response.output_text.delta':
                return obj.get('delta', '')
            elif kind in ('response.reasoning_summary_text.delta', 'response.reasoning_text.delta'):
                thinking = obj.get('delta', '')
                if isinstance(thinking, str) and thinking:
                    self.reasoning_delta = thinking
                    self._reasoning.append(thinking)
        return ''
