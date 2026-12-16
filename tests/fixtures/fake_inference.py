"""A tiny OpenAI-compatible inference server for tests: ``POST /chat/completions`` answers
``"<label>/<model>: <last user text>"`` and records each request (with its Authorization header)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


def serve(label: str) -> tuple[Any, str, list[dict]]:
    seen: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
            last = next((m["content"] for m in reversed(body["messages"]) if m["role"] == "user"), "")
            answer = {"choices": [{"finish_reason": "stop",
                                   "message": {"role": "assistant", "content": f"{label}/{body['model']}: {last}"}}]}
            data = json.dumps(answer).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/v1", seen
