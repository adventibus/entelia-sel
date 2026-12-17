"""``python real_worker.py <engine> <token file> <config.json> <name> <type>...``: one Worker process."""
import json
import sys
from pathlib import Path

import httpx
from entelia.client import EngineClient
from entelia.testing import compares_views
from entelia_std.runtime import serve

from real_programs import CLASSES

engine, token_file, config, name, *types = sys.argv[1:]
cfg = json.loads(Path(config).read_text())
kw = {k: cfg[k] for k in ("lease_ms", "heartbeat_ms", "wait_ms", "isolation") if k in cfg}


class LosesAnswers(httpx.BaseTransport):
    """Every n-th commit's answer is lost after the Engine has applied it."""

    def __init__(self, n):
        self.inner, self.n, self.count = httpx.HTTPTransport(), n, 0

    def handle_request(self, request):
        response = self.inner.handle_request(request)
        if request.url.path == "/v1/engine/commit":
            self.count += 1
            if self.count % self.n == 0:
                response.read()
                with open(cfg["lost_log"], "a") as f:
                    f.write("lost\n")
                raise httpx.ReadTimeout("the answer is lost")
        return response


token = Path(token_file).read_text().strip()
kw["client"] = compares_views(EngineClient(engine, token, transport=LosesAnswers(cfg.get("lose_answers") or 10**9)))
serve(engine, token, [CLASSES[t]() for t in types], cfg, worker_id=name, **kw).run()
