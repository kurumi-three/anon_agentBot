"""Smoke: a real conversation routes images to the vision model, then offloads.

A fake OpenAI-compatible endpoint records every request body, so this proves the
protocol layer and the routing policy together:

  1. turn 1 carries a pasted image -> runs on the vision provider and the body
     contains an ``image_url`` part with a base64 data URL.
  2. turn 2 is plain text -> runs on the main provider, contains a text
     placeholder for the earlier image, and contains no image part at all.

Run:
  PYTHONIOENCODING=utf-8 QT_QPA_PLATFORM=offscreen \
    .venv/Scripts/python.exe tools/smoke_image_routing.py
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

REQUESTS: list[dict] = []
LOCK = threading.Lock()


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        with LOCK:
            REQUESTS.append({"path": self.path, "body": body, "model": body.get("model")})
        payload = json.dumps({
            "id": "chatcmpl-smoke",
            "object": "chat.completion",
            "created": 0,
            "model": body.get("model", "smoke"),
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "看到了"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_args) -> None:
        return


def png_bytes() -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (96, 64), (40, 120, 200)).save(buffer, format="PNG")
    return buffer.getvalue()


def image_parts(body: dict) -> list[dict]:
    out = []
    for message in body.get("messages") or []:
        content = message.get("content")
        if isinstance(content, list):
            out.extend(part for part in content if part.get("type") == "image_url")
    return out


def text_of(body: dict) -> str:
    chunks = []
    for message in body.get("messages") or []:
        content = message.get("content")
        if isinstance(content, str):
            chunks.append(content)
        elif isinstance(content, list):
            chunks.extend(str(part.get("text") or "") for part in content
                          if part.get("type") == "text")
    return "\n".join(chunks)


def wait_until_idle(session_id: str, timeout: float = 90.0) -> bool:
    """Block until no turn of the session is still running."""
    from personai.agent import sessions as agent_sessions

    deadline = time.time() + timeout
    while time.time() < deadline:
        statuses = [str(turn.get("status") or "") for turn in agent_sessions.list_turns(session_id)]
        if statuses and not any(status == "running" for status in statuses):
            return True
        time.sleep(0.1)
    return False


def wait_for(count: int, timeout: float = 60.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with LOCK:
            if len(REQUESTS) >= count:
                return True
        time.sleep(0.05)
    return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--main-vision', action='store_true')
    args = parser.parse_args()
    main_model = 'multimodal-main' if args.main_vision else 'text-only-model'
    temp = tempfile.TemporaryDirectory(prefix="img-route-")
    os.environ["PERSONAI_DATA_DIR"] = temp.name

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}/v1"

    data_dir = Path(temp.name)
    (data_dir / "model-providers.json").write_text(json.dumps([
        {"id": "p_main", "name": "main", "baseUrl": base, "apiKey": "k",
         "model": main_model, "supportsImages": args.main_vision, "enabled": True, "protocol": "openai"},
        {"id": "p_vision", "name": "vision", "baseUrl": base, "apiKey": "k",
         "model": "smoke-vision-model", "enabled": True, "protocol": "openai"},
    ]), encoding="utf-8")
    (data_dir / "app-config.json").write_text(json.dumps({
        "selectedProviderId": "p_main", "visionProviderId": "p_vision",
    }), encoding="utf-8")

    from personai.agent.harness import HarnessRuntime
    from personai.attachments import store as attachment_store
    from personai.common.log import close_file_handlers

    ref = attachment_store.admit(png_bytes(), declared_media_type="image/png", name="pasted.png")
    runtime = HarnessRuntime()
    report: dict = {"attachment": ref.to_json()}

    started = runtime.start_conversation("这张图是什么颜色", channel="desktop",
                                         attachments=[ref])
    session_id = started.get("sessionId")
    report["session_id"] = session_id
    report["turn1_arrived"] = wait_for(1)

    from personai.agent import sessions as agent_sessions

    first = REQUESTS[0] if REQUESTS else {}
    report["turn1_model"] = first.get("model")
    parts = image_parts(first.get("body") or {})
    report["turn1_image_parts"] = len(parts)
    report["turn1_is_data_url"] = bool(
        parts and str(parts[0].get("image_url", {}).get("url", "")).startswith("data:image/png;base64,"))
    report["turn1_has_text"] = "这张图是什么颜色" in text_of(first.get("body") or {})

    report["turn1_idle"] = wait_until_idle(session_id)
    before = len(REQUESTS)
    runtime.send(session_id, "那它大不大", command_type="input")
    report["turn2_arrived"] = wait_for(before + 1)
    report["turn2_idle"] = wait_until_idle(session_id)
    second = REQUESTS[before] if len(REQUESTS) > before else {}
    report["turn2_model"] = second.get("model")
    report["turn2_image_parts"] = len(image_parts(second.get("body") or {}))
    body2 = text_of(second.get("body") or {})
    report["turn2_has_placeholder"] = "看不到图片内容" in body2
    report["turn2_has_user_text"] = "那它大不大" in body2

    report["requests_seen"] = len(REQUESTS)
    report["vision_model_name"] = "smoke-vision-model"
    report["ok"] = (
        report["turn1_model"] == (main_model if args.main_vision else "smoke-vision-model")
        and report["turn1_image_parts"] == 1
        and report["turn1_is_data_url"]
        and report["turn1_has_text"]
        and report["turn2_model"] == main_model
        and report["turn2_image_parts"] == (1 if args.main_vision else 0)
        and report["turn2_has_placeholder"] is (not args.main_vision)
        and report["turn2_has_user_text"]
    )
    output = ROOT / 'test-results/admin-scroll-vision'
    output.mkdir(exist_ok=True)
    (output / ('route-main.json' if args.main_vision else 'route-fallback.json')).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print("IMAGE_ROUTING=" + json.dumps(report, ensure_ascii=False))
    server.shutdown()
    server.server_close()
    close_file_handlers()
    temp.cleanup()
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
