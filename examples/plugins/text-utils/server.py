"""Dependency-free MCP 2024-11-05 tools server. Logs must not use stdout."""
import json
import sys

TOOL = {
    "name": "text_stats",
    "description": "统计用户传入文本的字符数、非空白字符数和行数。",
    "inputSchema": {
        "type": "object",
        "properties": {"text": {"type": "string", "maxLength": 20000}},
        "required": ["text"],
        "additionalProperties": False,
    },
}


def handle(method, params):
    if method == "initialize":
        return {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                "serverInfo": {"name": "personai-text-utils", "version": "1.0.0"}}
    if method == "tools/list":
        return {"tools": [TOOL]}
    if method == "tools/call":
        args = params.get("arguments", {})
        text = args.get("text") if isinstance(args, dict) else None
        if params.get("name") != "text_stats" or not isinstance(text, str) or len(text) > 20000:
            return {"isError": True, "content": [{"type": "text", "text": "需要至多 20000 字符的 text 参数。"}]}
        value = {"characters": len(text), "nonWhitespace": sum(not c.isspace() for c in text),
                 "lines": len(text.splitlines())}
        return {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]}
    raise ValueError("Method not found")


for line in sys.stdin:
    try:
        request = json.loads(line)
        if "id" not in request:
            continue
        try:
            reply = {"result": handle(request["method"], request.get("params", {}))}
        except (KeyError, ValueError):
            reply = {"error": {"code": -32601, "message": "Unsupported method"}}
        reply.update(jsonrpc="2.0", id=request["id"])
        print(json.dumps(reply, ensure_ascii=False), flush=True)
    except (ValueError, TypeError):
        break
