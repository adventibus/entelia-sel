"""A fake OpenAI-compatible Chat Completions server for the Model contract tests: a backend the test scripts.

``serve()`` starts it in a thread and returns it. ``script`` is a list of what to do with the next requests, one item
each, the last repeated: ``{"text": str, "calls"?: [{id, name, input}], "usage"?: {...}}`` answers;
``{"status": int, "message"?: str}`` answers that error status; ``{"hang": s, "then"?: item}`` waits ``s`` seconds
first. ``requests`` keeps every request body received, in order.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Fake:
    def __init__(self) -> None:
        self.script: list[dict] = [{"text": "hello"}]
        self.requests: list[dict] = []
        self.lock = threading.Lock()
        self.server: ThreadingHTTPServer | None = None

    @property
    def url(self) -> str:
        assert self.server is not None
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def next(self, body: dict) -> dict:
        with self.lock:
            self.requests.append(body)
            return self.script.pop(0) if len(self.script) > 1 else self.script[0]

    def stop(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()


def _reply(item: dict, body: dict) -> tuple[int, dict]:
    if "hang" in item:
        time.sleep(item["hang"])
        item = item.get("then", {"text": "late"})
    if "status" in item:
        return item["status"], {"error": {"message": item.get("message", "fake error"), "type": "fake"}}
    calls = [{"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": json.dumps(c["input"])}}
             for c in item.get("calls", [])]
    message = {"role": "assistant", "content": item.get("text", "")}
    if calls:
        message["tool_calls"] = calls
    usage = item.get("usage", {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10})
    return 200, {"id": "fake-1", "object": "chat.completion", "model": body.get("model", "fake"),
                 "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if calls else "stop"}],
                 "usage": usage}


def serve() -> Fake:
    fake = Fake()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            size = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(size) or b"{}")
            except ValueError:
                body = {}
            status, out = _reply(fake.next(body), body)
            data = json.dumps(out).encode()
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *a) -> None:
            pass

    fake.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=fake.server.serve_forever, daemon=True).start()
    return fake
