"""Run with python server.py on the same loopback network as PersonAI."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATUS = {"completed": "已完成", "failed": "失败", "interrupted": "已中断", "cancelled": "已取消"}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/mcp":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 16_384:
                self.send_error(413)
                return
            request = json.loads(self.rfile.read(length))
            method = request["method"]
            if method == "notifications/initialized":
                self.send_response(202)
                self.end_headers()
                return
            response = {"jsonrpc": "2.0", "id": request["id"]}
            if method == "initialize":
                result = {"protocolVersion": "2025-03-26", "serverInfo": {"name": "task-status", "version": "1"},
                          "capabilities": {"tools": {}, "experimental": {"org.personai/events-v1": {}}}}
            elif method == "tools/list":
                result = {"tools": []}
            elif method == "org.personai/events/handle":
                result = self.handle_event(request["params"])
            else:
                result = None
                response["error"] = {"code": -32601, "message": "Unknown method"}
            if result is not None:
                response["result"] = result
            body = json.dumps(response, ensure_ascii=False).encode("utf-8")
        except (ValueError, KeyError, TypeError):
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_event(self, event):
        if event["type"] != "agent.runtime.finished":
            raise ValueError("Unsupported event")
        return {"statusText": "最近任务" + STATUS[event["status"]]}


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", 8931), Handler) as server:
        print("任务状态示例监听 http://127.0.0.1:8931/mcp", flush=True)
        server.serve_forever()
